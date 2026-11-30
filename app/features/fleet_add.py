"""Feature: put an EXTERNAL employee (driver) into an organisation (车队 or 站点) with a post.

Command: `添加 <手机号> <组织名> <岗位名>`, the three in any order, e.g. `添加 7725550001 LDJ-M88 Driver`.
  phone  = external employee, must match exactly one active person whose detail phone agrees.
  group  = 所属组织 name from DMS (LDJ-M88 = 车队 under station LDJ01; LDJ01 = 站点), exact, case-insensitive.
  post   = a post the operator may assign in that group (listGroupPostLessCurrWeight), exact name or code.
Effect = what the 修改 dialog sends (HAR): the person's baseUserGroupsDTOList plus this assignment.
  * not in the group yet  -> group joins the list with [post]
  * already in the group  -> post is appended to that group's postList (already there = no-op)
DMS allows only ONE 车队 (type 2) per person ("所属组织不能有多个供应商", HAR): refused up front, nothing is sent.
`移出 <手机号> <组织名> [岗位]` is the reverse (same dialog, one entry fewer): with a post it removes that post
(the last post of a group takes the group with it); without a post it removes the whole group entry.
A person must keep at least one organisation. Removal was not captured in a HAR: the save is verified by reading
the employee back and escalated to a human if DMS did not apply it.
Two steps like reset: prepare() -> confirm card -> execute() (re-reads everything; the card may be stale).
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from ..core.audit import Audit
from ..core.card import with_cancel
from ..core.dms import ACTIVE, DmsAuthError, DmsClient, DmsError, Group, Staff, same_phone
from ..core.outcome import (CONFIRM, DONE, DRY, ESCALATE, INVALID, NOOP, NOTFOUND, TOKEN_HELP, Ctx,
                            Outcome)
from ..core.security import mask_phone, validate_phone

log = logging.getLogger(__name__)
FEATURE = "fleet_add"
KIND = {2: "车队", 3: "站点"}

USAGE_REMOVE = ("用法：@我 移出 <手机号> <组织/车队名> [岗位]（也可写 移除 / 去掉 / 删除 / remove），顺序不限\n"
                "例：@我 移出 7725550001 LDJ-M88 Driver（只去掉这个岗位）；@我 移出 7725550001 LDJ-M88（整个组织都移出）\n"
                "只用于外部员工（司机）；至少要保留一个组织。加 dry / 试运行 只预览。")
USAGE = ("用法：@我 添加 <手机号> <组织/车队名> <岗位>，三项顺序不限（逗号或空格隔开）\n"
         "例：@我 添加 7725550001 LDJ-M88 Driver\n"
         "只用于外部员工（司机）。一个人只能属于一个车队；岗位须是该组织下你有权分配的岗位。加 dry / 试运行 只预览。")


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s).casefold()


def _org_key(s: str) -> str:
    """Normalised organisation word without a trailing/leading 站点 / 车队 / 组织 label."""
    return re.sub(r"站点|车队|组织", "", _norm(s))


@dataclass(frozen=True)
class Plan:
    staff: Staff
    group: Group
    post_id: int | None          # None = remove the whole group entry
    post_name: str
    kind: str                    # "add_group" | "add_post" | "remove_post" | "remove_group"
    dtos: tuple[dict, ...]       # the full baseUserGroupsDTOList to save
    phone: str
    remove: bool = False


def _dtos(detail: dict) -> list[dict]:
    return [{"groupId": g["groupId"], "postList": list(g.get("postList") or [])}
            for g in detail.get("baseUserGroupsInfoVOS") or []]


class FleetService:
    def __init__(self, dms: DmsClient, audit: Audit, dry_run: bool):
        self.dms, self.audit, self.dry_run = dms, audit, dry_run

    def _base(self, ctx: Ctx, dry: bool, **kw) -> dict:
        return dict(feature=FEATURE, requester=ctx.requester, chat_id=ctx.chat_id, message_id=ctx.message_id,
                    target_kind="external", dry_run=dry, **kw)

    # ------------------------------------------------------------------ resolving
    def _group_and_post_text(self, words: tuple[str, ...]) -> tuple[Group | None, str, Outcome | None]:
        groups = self.dms.list_groups()
        by_name = {_norm(g.name): g for g in groups}

        def hit(w: str) -> Group | None:
            return by_name.get(_norm(w)) or (by_name.get(_org_key(w)) if _org_key(w) != _norm(w) else None)

        idx = [i for i, w in enumerate(words) if hit(w)]
        if len(idx) > 1:
            names = "、".join(words[i] for i in idx)
            return None, "", Outcome(INVALID, f"同时匹配到多个组织（{names}），请只写一个组织名。\n{USAGE}")
        if not idx:
            near = []
            for w in words:
                if len(w) >= 3:
                    near += [g.name for g in groups if _norm(w) in _norm(g.name)]
            hint = f" 相近的有：{'、'.join(dict.fromkeys(near[:8]))}。" if near else ""
            return None, "", Outcome(NOTFOUND, f"没有找到组织/车队名（如 LDJ-M88）。{hint}\n{USAGE}")
        group = hit(words[idx[0]])
        rest = " ".join(w for i, w in enumerate(words) if i != idx[0])
        return group, rest, None

    def _find_post(self, group: Group, text: str) -> tuple[tuple[int, str] | None, Outcome | None]:
        if not text.strip():
            return None, Outcome(INVALID, f"没有写岗位。\n{USAGE}")
        posts = self.dms.group_posts(group.group_id)
        hit = [(pid, name) for pid, name, code in posts if _norm(text) in (_norm(name), _norm(code))]
        if len(hit) == 1:
            return hit[0], None
        if len(hit) > 1:
            return None, Outcome(INVALID, f"岗位「{text}」匹配到多个，请写完整名称：{'、'.join(n for _, n in hit)}")
        names = "、".join(n for _, n, _c in posts[:15]) or "（无）"
        return None, Outcome(NOTFOUND, f"在 {group.name} 下找不到你可分配的岗位「{text}」。可选：{names}")

    def _plan(self, detail: dict, staff: Staff, group: Group, post: tuple[int, str], phone: str
              ) -> tuple[Plan | None, Outcome | None]:
        dtos = _dtos(detail)
        mine = next((d for d in dtos if int(d["groupId"]) == group.group_id), None)
        who = f"工号 {staff.user_no}（{staff.name_masked}）"
        if mine is not None:
            if post[0] in mine["postList"]:
                return None, Outcome(NOOP, f"{who} 在 {group.name} 里已经有岗位「{post[1]}」，无需修改。")
            mine["postList"].append(post[0])
            kind = "add_post"
        else:
            if group.type == 2:                          # DMS: only one 车队 per person
                by_id = {g.group_id: g for g in self.dms.list_groups()}
                have = [by_id[int(d["groupId"])].name for d in dtos
                        if int(d["groupId"]) in by_id and by_id[int(d["groupId"])].type == 2]
                if have:
                    return None, Outcome(INVALID, f"{who} 已属于车队 {'、'.join(have)}，一个人只能属于一个车队，"
                                                  f"不能再加 {group.name}。如需换车队，请先在 DMS 里移出原车队。")
            dtos.append({"groupId": group.group_id, "postList": [post[0]]})
            kind = "add_group"
        return Plan(staff, group, post[0], post[1], kind, tuple(dtos), phone), None

    def _plan_remove(self, detail: dict, staff: Staff, group: Group, post: tuple[int, str] | None, phone: str
                     ) -> tuple[Plan | None, Outcome | None]:
        dtos = _dtos(detail)
        mine = next((d for d in dtos if int(d["groupId"]) == group.group_id), None)
        who = f"工号 {staff.user_no}（{staff.name_masked}）"
        if mine is None:
            return None, Outcome(NOOP, f"{who} 不在 {group.name} 里，无需移出。")
        if post is not None:
            if post[0] not in mine["postList"]:
                return None, Outcome(NOOP, f"{who} 在 {group.name} 里没有岗位「{post[1]}」，无需移除。")
            mine["postList"].remove(post[0])
        whole = post is None or not mine["postList"]          # last post leaves -> the group entry goes too
        if whole:
            dtos = [d for d in dtos if int(d["groupId"]) != group.group_id]
            if not dtos:
                return None, Outcome(INVALID, f"{who} 只剩 {group.name} 这一个组织，移出后就没有任何组织了。"
                                              "请先给他加入新的组织，或到 DMS 里处理。")
        return Plan(staff, group, post[0] if post else None, post[1] if post else "",
                    "remove_group" if whole else "remove_post", tuple(dtos), phone, remove=True), None

    def _load_staff(self, raw_phone: str, base: dict) -> tuple[tuple[Staff, dict, str] | None, Outcome | None]:
        phone, err = validate_phone(raw_phone)
        if not phone:
            self.audit.log(event="invalid_phone", phone=raw_phone, detail=err, **base)
            return None, Outcome(INVALID, err)
        base["phone"] = phone
        found = self.dms.search_external_by_phone(phone)
        if not found:
            self.audit.log(event="not_found", **base)
            return None, Outcome(NOTFOUND, f"{phone} 不存在（外部员工），请核对手机号后重发。")
        if len(found) > 1:
            reason = f"匹配到 {len(found)} 个外部员工"
            self.audit.log(event="escalate", detail=reason, **base)
            return None, Outcome(ESCALATE, f"{reason}，已转人工处理。", reason)
        staff = found[0]
        detail = self.dms.get_detail(staff.user_id_str)
        if not same_phone(detail.get("phoneNumber", ""), phone):
            reason = "详情中的手机号与查询手机号不一致"
            self.audit.log(event="escalate", target_user_no=staff.user_no, detail=reason, **base)
            return None, Outcome(ESCALATE, f"{reason}，已转人工处理。", reason)
        if str(detail.get("status", "")) != ACTIVE:
            self.audit.log(event="inactive", target_user_no=staff.user_no, **base)
            return None, Outcome(INVALID, f"工号 {staff.user_no} 已离职，不能修改。")
        return (staff, detail, phone), None

    # ------------------------------------------------------------------ step 1
    def prepare(self, raw_phone: str, words: tuple[str, ...], ctx: Ctx, dry: bool = False,
                remove: bool = False) -> tuple[Outcome, Plan | None]:
        dry = dry or self.dry_run
        base = self._base(ctx, dry)
        if not words:
            return Outcome(INVALID, USAGE_REMOVE if remove else USAGE), None
        try:
            group, post_text, bad = self._group_and_post_text(words)
            if bad:
                self.audit.log(event="not_found", detail=f"words={' '.join(words)[:60]}", **base)
                return bad, None
            if remove and not post_text.strip():
                post = None                                      # no post named: take the whole group out
            else:
                post, bad = self._find_post(group, post_text)
                if bad:
                    self.audit.log(event="not_found", detail=f"post={post_text[:40]}", **base)
                    return bad, None
            loaded, bad = self._load_staff(raw_phone, base)
            if bad:
                return bad, None
            staff, detail, phone = loaded
            plan, bad = (self._plan_remove if remove else self._plan)(detail, staff, group, post, phone)
            if bad:
                self.audit.log(event="noop" if bad.kind == NOOP else "refused", target_user_no=staff.user_no,
                               detail=f"{group.name}/{post[1] if post else '*'}", **base)
                return bad, None
        except DmsAuthError as e:
            return self._auth(e, base), None
        except DmsError as e:
            log.exception("DMS error")
            self.audit.log(event="dms_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e)), None
        self.audit.log(event="prepared", target_user_no=staff.user_no,
                       detail=f"{group.name}/{post[1] if post else '*'} {plan.kind}", **base)
        return Outcome(CONFIRM, f"{group.name} · {post[1] if post else '全部'}"), plan

    def _auth(self, e: Exception, base: dict) -> Outcome:
        self.audit.log(event="auth_error", detail=str(e), **base)
        return Outcome(ESCALATE, "DMS 登录已失效，已通知管理员，请稍后再试。", f"DMS token 失效/无权限：{e}\n{TOKEN_HELP}")

    def _current(self, detail: dict) -> str:
        """What the person belongs to right now: one line per organisation with its post names.
        Never raises: the change is already saved, a failed read-back only shortens the message."""
        try:
            by_id = {g.group_id: g for g in self.dms.list_groups()}
            lines = []
            for g in detail.get("baseUserGroupsInfoVOS") or []:
                gid = int(g["groupId"])
                grp = by_id.get(gid)
                try:
                    names = {p: n for p, n, _c in self.dms.group_posts(gid)}
                except DmsError:
                    names = {}
                posts = "、".join(names.get(p, f"岗位#{p}") for p in g.get("postList") or []) or "无岗位"
                lines.append(f"· {KIND.get(grp.type, '组织') if grp else '组织'} {grp.name if grp else gid}：{posts}")
            return "\n".join(lines) or "（没有组织）"
        except Exception:  # noqa: BLE001
            log.exception("could not render current assignments")
            return "（读取失败，请到 DMS 页面查看）"

    # ------------------------------------------------------------------ step 2
    def execute(self, user_id_str: str, group_id: int, post_id: int | None, phone: str, dry: bool, ctx: Ctx,
                remove: bool = False) -> Outcome:
        dry = dry or self.dry_run
        base = self._base(ctx, dry, phone=phone)
        user_no = ""
        try:
            group = next((g for g in self.dms.list_groups() if g.group_id == group_id), None)
            post = (next(((p, n) for p, n, _c in self.dms.group_posts(group_id) if p == post_id), None)
                    if group and post_id is not None else None)
            if not group or (post_id is not None and not post):
                return Outcome(NOTFOUND, "组织或岗位已不存在，或你无权分配该岗位，请重新发起。")
            detail = self.dms.get_detail(user_id_str)
            user_no = str(detail.get("userNo", ""))
            if not same_phone(detail.get("phoneNumber", ""), phone) or str(detail.get("status", "")) != ACTIVE:
                self.audit.log(event="escalate", target_user_no=user_no, detail="detail changed since card", **base)
                return Outcome(ESCALATE, "员工信息与确认时不一致（手机号或在职状态变了），已转人工处理。",
                               f"工号 {user_no}：确认后员工详情的手机号或状态变化")
            staff = Staff("external", user_id_str, user_no, detail.get("userName") or "", "", "", "",
                          str(detail.get("status", "")))
            plan, bad = (self._plan_remove if remove else self._plan)(detail, staff, group, post, phone)
            if bad:
                self.audit.log(event="noop" if bad.kind == NOOP else "refused", target_user_no=user_no,
                               detail=f"{group.name}/{post[1] if post else '*'}", **base)
                return bad
            what = f"{group.name}/{post[1] if post else '*'} {plan.kind}"
            if dry:
                self.audit.log(event="dry_run", target_user_no=user_no, detail=what, **base)
                return Outcome(DRY, f"[试运行] 工号 {user_no} 将{_describe(plan)}，未写入 DMS。")
            self.audit.log(event="attempt", target_user_no=user_no, detail=what, **base)   # log BEFORE writing
            self.dms.update_external_groups(detail, list(plan.dtos),
                                            [int(d["groupId"]) for d in plan.dtos] if remove else None)
            after = self.dms.get_detail(user_id_str)
            mine = next((g for g in after.get("baseUserGroupsInfoVOS") or [] if int(g["groupId"]) == group_id), None)
            ok = {"add_group": mine is not None and post_id in (mine.get("postList") or []),
                  "add_post": mine is not None and post_id in (mine.get("postList") or []),
                  "remove_group": mine is None,
                  "remove_post": mine is not None and post_id not in (mine.get("postList") or [])}[plan.kind]
            if not ok:
                reason = "保存后员工详情里的组织/岗位与预期不符"
                self.audit.log(event="verify_failed", target_user_no=user_no, detail=reason, **base)
                return Outcome(ESCALATE, f"工号 {user_no} 修改未生效，已转人工处理。", reason)
            self.audit.log(event="ok", target_user_no=user_no, detail=what, **base)
            return Outcome(DONE, f"工号 {user_no}（{plan.staff.name_masked}）已{_describe(plan, done=True)}。\n\n"
                                 f"该员工目前的组织/岗位：\n{self._current(after)}")
        except DmsAuthError as e:
            return self._auth(e, base)
        except DmsError as e:
            self.audit.log(event="dms_error", target_user_no=user_no, detail=str(e), **base)
            if "供应商" in (e.msg or ""):               # DMS's own one-车队 rule: the requester can act on it
                return Outcome(INVALID, f"DMS 拒绝：{e.msg}。这个人已属于另一个车队，不能再加。")
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e))
        except Exception as e:  # noqa: BLE001 - must reach the owner
            log.exception("unhandled error")
            try:
                self.audit.log(event="error", target_user_no=user_no, detail=repr(e), **base)
            except Exception:  # noqa: BLE001
                log.exception("audit also failed")
            return Outcome(ESCALATE, "机器人内部错误，已转人工处理。", repr(e))


def _describe(plan: Plan, done: bool = False) -> str:
    g = f"{KIND.get(plan.group.type, '组织')} {plan.group.name}"
    if plan.kind == "add_group":
        return f"加入 {g}，岗位「{plan.post_name}」"
    if plan.kind == "remove_group":
        extra = f"（去掉岗位「{plan.post_name}」后该组织下已无岗位）" if plan.post_name else "（含其下全部岗位）"
        return f"移出 {g}{extra}"
    if plan.kind == "remove_post":
        return f"从 {g} 里移除岗位「{plan.post_name}」"
    return f"在 {g} 里追加岗位「{plan.post_name}」"


def _confirm_card(plan: Plan, ctx: Ctx, dry: bool, nonce: str) -> dict:
    s = plan.staff
    body = (f"**员工**：{s.name_masked}（工号 {s.user_no}，外部员工）\n**手机**：{mask_phone(plan.phone)}\n"
            f"**现有组织**：{s.group_names or '-'}\n**现有岗位**：{s.post_name or '-'}\n\n"
            f"**将{_describe(plan)}**")
    tail = "确认后写入 DMS。"
    if plan.remove:
        tail = "移出后该员工将失去对应的访问权限，请核对无误再确认。\n" + tail
    if dry:
        tail = "**【试运行】点确认只预览，不会写入 DMS。**\n" + tail
    return {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "移出组织 / 岗位" if plan.remove else "添加组织 / 岗位"},
                       "template": "red" if plan.remove else "orange"},
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": f"{body}\n\n{tail}"}},
                {"tag": "action", "actions": [{
                    "tag": "button", "type": "danger",
                    "text": {"tag": "plain_text", "content": "确认移出" if plan.remove else "确认添加"},
                    "value": {"act": "fleet_rm" if plan.remove else "fleet", "requester": ctx.requester,
                              "uid": s.user_id_str, "gid": plan.group.group_id, "pid": plan.post_id,
                              "phone": plan.phone, "dry": dry, "nonce": nonce, "rm": plan.remove}}]}]}


def confirm_card(plan: Plan, ctx: Ctx, dry: bool, nonce: str) -> dict:
    return with_cancel(_confirm_card(plan, ctx, dry, nonce), ctx.requester, "fleet_rm" if plan.remove else "fleet", nonce)
