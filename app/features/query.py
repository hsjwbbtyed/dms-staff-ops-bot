"""Feature: look up an employee by phone number and show a card with what they have now (read-only).

Command: `查询 <手机号>` (also 查看 / 查一下 / query).
Searches external staff (drivers) and internal staff; for each match shows name, employee no, type, status,
the organisations (站点/车队) with their post names, and for internal staff the menu permissions by name.
Nothing is written. A match is only shown when the phone in the detail record agrees with the one asked for.
"""
from __future__ import annotations

import logging
import time

from ..core.audit import Audit
from ..core.dms import STATUS_NAME, DmsAuthError, DmsClient, DmsError, Staff, same_phone
from ..core.outcome import DONE, ESCALATE, INVALID, NOTFOUND, TOKEN_HELP, Ctx, Outcome
from ..core.security import validate_phone
from .fleet_add import FleetService
from .menu_grant import _walk

log = logging.getLogger(__name__)
FEATURE = "query"
MAX_MATCHES = 3              # sections per card
MAX_NAMES = 30               # menu names listed per system
TREE_TTL_S = 600             # menu trees are big (13 systems): keep the id->name map for a while


class QueryService:
    def __init__(self, dms: DmsClient, audit: Audit):
        self.dms, self.audit = dms, audit
        self._fleet = FleetService(dms, audit, dry_run=True)       # reuse its "organisations + post names" renderer
        self._names: dict[int, tuple[str, str]] = {}                # menuId -> (system label, path)
        self._names_at = 0.0

    def _base(self, ctx: Ctx, **kw) -> dict:
        return dict(feature=FEATURE, requester=ctx.requester, chat_id=ctx.chat_id, message_id=ctx.message_id, **kw)

    # ------------------------------------------------------------------ menus
    def _menu_names(self) -> dict[int, tuple[str, str]]:
        if self._names and time.time() - self._names_at < TREE_TTL_S:
            return self._names
        names: dict[int, tuple[str, str]] = {}
        for key, label in self.dms.menu_systems():
            for node, path, _anc in _walk(self.dms.menu_tree(key)):
                names.setdefault(int(node["menuId"]), (label, "/".join(path)))
        self._names, self._names_at = names, time.time()
        return names

    def _menus_text(self, user_id_str: str) -> str:
        try:
            items = self.dms.user_bind_menus(user_id_str)
        except DmsAuthError:
            raise
        except DmsError:
            items = None
        if items is None:
            return "读取失败，请到 DMS 页面查看"
        if not items:
            return "无"
        known: dict[str, list[str]] = {}
        unnamed: list[int] = []
        for it in items:
            mid = it.get("menuId") if isinstance(it, dict) else it
            try:
                mid = int(mid)
            except (TypeError, ValueError):
                continue
            if isinstance(it, dict) and it.get("menuName"):
                known.setdefault(str(it.get("systemName") or it.get("systemType") or "菜单"), []).append(str(it["menuName"]))
            else:
                unnamed.append(mid)
        if unnamed:
            try:
                names = self._menu_names()
            except DmsAuthError:
                raise
            except DmsError:
                names = {}
            lost = 0
            for mid in sorted(set(unnamed)):
                if mid in names:
                    known.setdefault(names[mid][0], []).append(names[mid][1])
                else:
                    lost += 1
            if lost:
                known.setdefault("其他", []).append(f"另有 {lost} 项未能识别名称")
        lines = []
        for system, ms in known.items():
            shown = "、".join(ms[:MAX_NAMES]) + (f"…等共 {len(ms)} 项" if len(ms) > MAX_NAMES else "")
            lines.append(f"**{system}**（{len(ms)} 项）：{shown}")
        return "\n".join(lines)

    # ------------------------------------------------------------------ lookup
    def _section(self, kind: str, staff: Staff, detail: dict, phone: str) -> str:
        internal = kind == "internal"
        mold = {"0": "正式员工", "1": "临时工"}.get(str(detail.get("userMold", staff.mold)), "")
        status = STATUS_NAME.get(str(detail.get("status", staff.status)), "未知")
        lines = [f"**{'内部员工' if internal else '外部员工（司机）'}**",
                 f"**姓名**：{detail.get('userName') or staff.name_masked}",
                 f"**工号**：{staff.job_number or staff.user_no}",
                 f"**手机**：{detail.get('phoneNumber') or phone}",
                 f"**状态**：{status}"]
        if internal and mold:
            lines.append(f"**类型**：{mold}")
        head = "\n".join(lines)
        body = f"**站点 / 组织与岗位**\n{self._fleet._current(detail)}"
        if internal:
            body += f"\n\n**菜单权限**\n{self._menus_text(staff.user_id_str)}"
        return f"{head}\n\n{body}"

    def run(self, raw_phone: str, ctx: Ctx) -> tuple[Outcome, dict | None]:
        phone, err = validate_phone(raw_phone or "")
        if not phone:
            self.audit.log(event="invalid_phone", phone=raw_phone or "", detail=err, **self._base(ctx))
            return Outcome(INVALID, err or "没有识别到手机号。"), None
        base = self._base(ctx, phone=phone)
        sections: list[str] = []
        users: list[str] = []
        try:
            for kind, search in (("external", self.dms.search_external_by_phone),
                                 ("internal", self.dms.search_internal_by_phone)):
                for staff in search(phone):
                    detail = self.dms.get_detail(staff.user_id_str)
                    if not same_phone(detail.get("phoneNumber", ""), phone):
                        continue                                    # fuzzy hit on somebody else
                    users.append(staff.user_no)
                    if len(sections) < MAX_MATCHES:
                        sections.append(self._section(kind, staff, detail, phone))
        except DmsAuthError as e:
            self.audit.log(event="auth_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 登录已失效，已通知管理员，请稍后再试。", f"DMS token 失效/无权限：{e}\n{TOKEN_HELP}"), None
        except DmsError as e:
            log.exception("DMS error")
            self.audit.log(event="dms_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e)), None
        if not sections:
            self.audit.log(event="not_found", **base)
            return Outcome(NOTFOUND, f"{phone} 不存在（外部和内部员工里都查不到），请核对手机号后重发。"), None
        self.audit.log(event="queried", target_user_no=",".join(users), detail=f"matches={len(users)}", **base)
        return Outcome(DONE, f"{phone} 查到 {len(users)} 人"), _card(sections, len(users))


def _card(sections: list[str], total: int) -> dict:
    elements: list[dict] = []
    for i, s in enumerate(sections):
        if i:
            elements.append({"tag": "hr"})
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": s}})
    if total > len(sections):
        elements.append({"tag": "note", "elements": [{"tag": "plain_text", "content": f"另有 {total - len(sections)} 人未显示"}]})
    return {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "员工权限查询"}, "template": "blue"},
            "elements": elements}
