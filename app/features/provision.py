"""Feature: open a temp-worker ("虚拟号") account and assign 站点PDA menus.

Message example:
    IT同事帮忙开一个DEN01 的虚拟号，功能需要"站点签入","签到签退","退回站点","扫描查单","重派扫描","上架"

The text only *pre-fills* a form card; the requester reviews/edits it and submits.
Flow on submit (all HAR-verified, see core/dms.py):
    station -> group, region -> department, fixed post -> create 临时工 -> re-search by phone
    -> tick the PDA menus (userBindMenu) -> sendUserPwd to the REQUESTER's own mailbox.
Dry run (default) does every lookup but writes nothing.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Callable

from ..core.audit import Audit
from ..core.dms import (DmsAuthError, DmsClient, DmsError, DmsRateLimited)
from ..core.outcome import DENIED, DONE, DRY, ESCALATE, INVALID, Ctx, Outcome
from ..core.security import mask_email, mask_phone, validate_phone

log = logging.getLogger(__name__)
FEATURE = "provision"

PDA_TAB = "站点PDA"                      # menu system the permissions live in (菜单分配 dialog)
DEFAULT_POST = "PDA签到、签退、查单"      # post given to the virtual account
# Station group's region (大区) -> department (所属组织) of that region.
REGION_TEAM = {"美西大区": "WE Team", "大湖区": "GL Team", "东北区": "NE Team",
               "德州大区": "TX Team", "中南大区": "MS Team", "佛州区": "FL Team"}

# option key -> (label on the form, [menu node names to tick in the PDA tree]).
# "签到签退" expands to 司机签到 + 司机签退. Selecting a node also ticks all its children.
PERMISSIONS: dict[str, tuple[str, list[str]]] = {
    "站点签入": ("站点签入", ["站点签入"]),
    "签到签退": ("签到签退", ["司机签到", "司机签退"]),
    "退回站点": ("退回站点", ["退回站点"]),
    "扫描查单": ("扫描查单", ["扫描查单"]),
    "重派扫描": ("重派扫描", ["重派扫描"]),
    "上架": ("上架", ["上架"]),
}
_ALIASES = {"站点签入": "站点签入", "签入": "站点签入",
            "签到签退": "签到签退", "司机签到": "签到签退", "司机签退": "签到签退", "签到": "签到签退",
            "退回站点": "退回站点", "退回": "退回站点",
            "扫描查单": "扫描查单", "查单": "扫描查单",
            "重派扫描": "重派扫描", "重派": "重派扫描", "上架": "上架"}
TRIGGERS = ("开号", "虚拟号", "新增临时工", "临时工", "开通账号", "开一个账号", "开个账号")
_STATION = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{3}\d{2})(?![A-Za-z0-9])")


@dataclass
class ProvisionRequest:
    station: str = ""
    permissions: list[str] = field(default_factory=list)   # option keys, PERMISSIONS order
    phone: str = ""


def is_provision_request(text: str) -> bool:
    return any(t in text for t in TRIGGERS)


def parse_request(text: str, phone: str | None = None) -> ProvisionRequest:
    m = _STATION.search(text)
    found = {_ALIASES[a] for a in _ALIASES if a in text}
    return ProvisionRequest(station=m.group(1).upper() if m else "",
                            permissions=[k for k in PERMISSIONS if k in found], phone=phone or "")


# ---------------------------------------------------------------- menu tree -> userBindMenu list
def resolve_menus(tree: list[dict], perm_keys: list[str], user_id: int,
                  system_type: int) -> tuple[list[dict], list[str]]:
    """Build the `userBindMenu` list (format taken from a HAR).

    For every wanted node: the node, all its descendants and all its ancestors are included.
    Leaf entries carry `parentNode`; entries that have children (or are top level) do not.
    Returns (entries, missing_names).
    """
    wanted = {n for k in perm_keys for n in PERMISSIONS[k][1]}
    nodes: dict = {}                       # menuId -> (node, parent_id)

    def index(items, parent):
        for n in items:
            nodes[n["menuId"]] = (n, parent)
            index(n.get("children") or [], n["menuId"])
    index(tree, None)

    order: list = []
    seen_ids: set = set()

    def add(mid):
        if mid not in seen_ids:
            seen_ids.add(mid)
            order.append(mid)

    def add_subtree(n):
        add(n["menuId"])
        for c in n.get("children") or []:
            add_subtree(c)

    found: set[str] = set()
    for mid, (n, parent) in nodes.items():
        if n["menuName"] in wanted and n["menuName"] not in found:
            found.add(n["menuName"])
            while parent is not None:
                add(parent)
                parent = nodes[parent][1]
            add_subtree(n)

    def depth(mid) -> int:
        d = 0
        while nodes[mid][1] is not None:
            mid, d = nodes[mid][1], d + 1
        return d

    entries = []
    for mid in sorted(order, key=depth):   # parents before children
        n, parent = nodes[mid]
        e = {"menuId": mid, "userId": user_id, "systemType": system_type}
        if parent is not None and not n.get("children"):
            e["parentNode"] = parent
        entries.append(e)
    return entries, sorted(wanted - found)


# ---------------------------------------------------------------- form card
def provision_card(req: ProvisionRequest, ctx: Ctx) -> dict:
    perm_options = [{"text": {"tag": "plain_text", "content": label}, "value": key}
                    for key, (label, _) in PERMISSIONS.items()]

    def inp(name, label, default="", required=True, placeholder=None):
        e = {"tag": "input", "name": name, "required": required, "default_value": default,
             "label": {"tag": "plain_text", "content": label}}
        if placeholder:
            e["placeholder"] = {"tag": "plain_text", "content": placeholder}
        return e

    form = {"tag": "form", "name": "provision_form", "elements": [
        inp("name", "姓名", f"{req.station} Virtual" if req.station else "",
            placeholder="例如：DEN01 Virtual 1"),
        inp("phone", "手机号（10 位，唯一，用于检索）", req.phone),
        inp("station", "站点（如 DEN01）", req.station),
        inp("dept", "所属组织（可留空）", "", False, "留空则按站点所属大区自动匹配，如 美西大区 → WE Team"),
        {"tag": "multi_select_static", "name": "perms", "required": True,
         "placeholder": {"tag": "plain_text", "content": "站点PDA 权限"},
         "options": perm_options, "selected_values": req.permissions},
        {"tag": "button", "name": "submit", "action_type": "form_submit", "type": "primary",
         "text": {"tag": "plain_text", "content": "创建临时工并分配权限"},
         "value": {"act": "provision", "requester": ctx.requester}},
    ]}
    return {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "新增临时工（虚拟号）"}, "template": "blue"},
            "elements": [{"tag": "div", "text": {"tag": "lark_md", "content":
                          "请核对信息后提交。初始密码将发送到**你本人**的企业邮箱。"}}, form]}


# ---------------------------------------------------------------- service
class ProvisionService:
    def __init__(self, dms: DmsClient, audit: Audit, *, dry_run: bool,
                 requester_email: Callable[[Ctx], tuple[str, str]]):
        self.dms, self.audit, self.dry_run = dms, audit, dry_run
        self.requester_email = requester_email        # ctx -> (email, problem), as in reset_pwd

    def execute(self, form: dict, ctx: Ctx) -> Outcome:
        name, station = str(form.get("name", "")).strip(), str(form.get("station", "")).strip()
        dept_name = str(form.get("dept") or "").strip()
        perms = [p for p in (form.get("perms") or []) if p in PERMISSIONS]
        phone, err = validate_phone("".join(c for c in str(form.get("phone", "")) if c.isdigit()))
        base = dict(feature=FEATURE, requester=ctx.requester, chat_id=ctx.chat_id,
                    message_id=ctx.message_id, dry_run=self.dry_run, phone=phone or "")
        if not (name and station and perms):
            return Outcome(INVALID, "姓名、站点、权限不能为空，请重新发起。")
        if not phone:
            self.audit.log(event="invalid_phone", detail=err, **base)
            return Outcome(INVALID, err)
        email = ""
        try:
            email, problem = self.requester_email(ctx)
            if problem:
                self.audit.log(event="email_unresolved", detail=problem, **base)
                return Outcome(ESCALATE, "查不到你的邮箱，已转人工处理。", problem)
            base["email"] = email

            grp = self.dms.find_group(station)
            if not grp:
                return Outcome(INVALID, f"DMS 里找不到站点「{station}」，请核对后重新发起。")
            group_id, region = grp
            dept_name = dept_name or REGION_TEAM.get(region, "")
            dept_id = self.dms.find_dept_id(dept_name) if dept_name else None
            if dept_id is None:
                return Outcome(INVALID, f"站点 {station}（{region}）找不到对应的所属组织，"
                                        "请在表单「所属组织」里手动填写部门名称。")
            post_id = self.dms.find_post_id(group_id, DEFAULT_POST)
            if post_id is None:
                return Outcome(ESCALATE, f"站点 {station} 下没有岗位「{DEFAULT_POST}」，已转人工处理。",
                               f"group {group_id} has no post {DEFAULT_POST}")
            if self.dms.search_internal_by_phone(phone):
                self.audit.log(event="duplicate", **base)
                return Outcome(DENIED, f"手机号 {mask_phone(phone)} 已存在账号，未重复创建。")

            system_type = self.dms.system_type(PDA_TAB)
            if system_type is None:
                return Outcome(ESCALATE, f"找不到菜单系统「{PDA_TAB}」，已转人工处理。", "system type missing")
            _, missing = resolve_menus(self.dms.get_menu_tree(system_type), perms, 0, system_type)
            if missing:
                self.audit.log(event="menu_missing", detail=",".join(missing), **base)
                return Outcome(ESCALATE, f"{PDA_TAB}菜单里找不到：{'、'.join(missing)}，未创建账号，已转人工处理。",
                               f"menu nodes missing: {missing}")

            summary = f"{name}（站点 {station}，组织 {dept_name}，岗位 {DEFAULT_POST}，{mask_phone(phone)}）权限：{'、'.join(perms)}"
            if self.dry_run:
                self.audit.log(event="dry_run", detail=summary, **base)
                return Outcome(DRY, f"[试运行] 将创建临时工 {summary}，初始密码发到 {mask_email(email)}，未写入 DMS。")

            # Log BEFORE writing: if the audit store is broken we refuse to change DMS.
            self.audit.log(event="attempt", detail=summary, **base)
            uid = self.dms.create_temp_worker(user_no=self.dms.next_user_no(), name=name, phone=phone,
                                              dept_id=dept_id, group_id=group_id, post_id=post_id)
            self.audit.log(event="created", **base)
            # Re-search by phone (as the UI flow does) to get the numeric user id.
            found = [s for s in self.dms.search_internal_by_phone(phone) if s.user_id_str == uid] \
                or self.dms.search_internal_by_phone(phone)
            if len(found) != 1 or not found[0].user_id:
                reason = f"创建后按手机号检索到 {len(found)} 条"
                self.audit.log(event="escalate", detail=reason, **base)
                return Outcome(ESCALATE, f"账号已创建，但{reason}，未分配权限，已转人工处理。", reason)
            staff = found[0]
            entries, _ = resolve_menus(self.dms.get_menu_tree(system_type), perms, staff.user_id, system_type)
            self.dms.bind_menus(staff.user_id_str, entries)
            self.dms.send_pwd(staff.user_id_str, email)
            self.audit.log(event="ok", target_user_no=staff.user_no, detail=f"perms={perms}", **base)
            return Outcome(DONE, f"已创建临时工 {name}（工号 {staff.user_no}，站点 {station}，{mask_phone(phone)}），"
                                 f"已分配{PDA_TAB}权限：{'、'.join(perms)}。初始密码已发送到 {mask_email(email)}。")
        except DmsRateLimited:
            self.audit.log(event="dms_rate_limited", **base)
            return Outcome(DENIED, "DMS 提示请求过于频繁，请稍后再试（若已显示创建成功请勿重复提交）。")
        except DmsAuthError as e:
            self.audit.log(event="auth_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 登录已失效，已通知管理员，请稍后再试。", f"DMS token 失效/无权限：{e}")
        except DmsError as e:
            log.exception("DMS error")
            self.audit.log(event="dms_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，可能已部分创建，已转人工处理（请勿重复提交）。", str(e))
        except Exception as e:  # noqa: BLE001 - last resort, must reach the owner
            log.exception("unhandled error")
            try:
                self.audit.log(event="error", detail=repr(e), **base)
            except Exception:  # noqa: BLE001
                log.exception("audit also failed")
            return Outcome(ESCALATE, "机器人内部错误，可能已部分创建，已转人工处理（请勿重复提交）。", repr(e))
