"""Feature: add / remove an organisation + post of an INTERNAL employee (the 内部员工管理 修改 dialog).

Reached from 添加 / 移除 岗位 when the number turns out to be an internal employee (the driver flow said "not external, but
internal"). Same two steps as the driver flow: prepare() builds a confirm card, execute() (after the click) re-reads the
record, writes and verifies. Differences, on purpose:
  * only the owner / grant admins may use it (it hands out permissions to company staff),
  * no supplier rule (that is for 车队 of drivers), no delivery-task backup,
  * no 撤回 snapshot (the undo store restores the EXTERNAL endpoint only), the card and the result say so.
HAR: POST internalStaffUserUpdate, body = the detail with `baseUserGroupsDTOList` changed, userType "00".
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, replace

from ..core.audit import Audit
from ..core.card import with_cancel
from ..core.dms import per_user, ACTIVE, STATUS_NAME, DmsAuthError, DmsClient, DmsError, Group, Staff, same_phone
from ..core.outcome import CONFIRM, DONE, DRY, ESCALATE, INVALID, NOOP, NOTFOUND, Ctx, Outcome
from ..core.security import validate_phone
from .fleet_add import KIND, FleetService, Plan, _describe, _dtos

log = logging.getLogger(__name__)
FEATURE = "fleet_add"
ACT = "internal_post"


@dataclass(frozen=True)
class InternalDone(Outcome):
    """A finished change: `text` is the plain message, `card` the result card the bot sends instead (None = text only)."""
    card: dict | None = None


class InternalPostService:
    def __init__(self, dms: DmsClient, audit: Audit, fleet: FleetService, dry_run: bool):
        self.dms, self.audit, self.fleet, self.dry_run = dms, audit, fleet, dry_run

    def _base(self, ctx: Ctx, dry: bool, **kw) -> dict:
        return dict(feature=FEATURE, requester=ctx.requester, chat_id=ctx.chat_id, message_id=ctx.message_id,
                    target_kind="internal", dry_run=dry, **kw)

    @staticmethod
    def _who(staff: Staff) -> str:
        return f"工号 {staff.job_number or staff.user_no}（{staff.name or staff.name_masked}）"

    def _plan(self, detail: dict, staff: Staff, group: Group, post: tuple[int, str], phone: str, remove: bool
              ) -> tuple[Plan | None, Outcome | None]:
        dtos = _dtos(detail)
        mine = next((d for d in dtos if int(d["groupId"]) == group.group_id), None)
        who = self._who(staff)
        if remove:
            if mine is None:
                return None, Outcome(NOOP, f"{who} 不在 {group.name} 里，无需移除。")
            if post[0] not in mine["postList"]:
                return None, Outcome(NOOP, f"{who} 在 {group.name} 里没有岗位「{post[1]}」，无需移除。")
            if len(mine["postList"]) == 1:
                return None, Outcome(INVALID, f"「{post[1]}」是 {who} 在 {group.name} 里的最后一个岗位，移除后该组织下就没有岗位了，"
                                              "让他整个退出这个组织，机器人没有验证过，不处理。请先给他加另一个岗位再移除这个，或到 DMS 里处理。")
            mine["postList"].remove(post[0])
            return Plan(staff, group, post[0], post[1], "remove_post", tuple(dtos), phone, remove=True), None
        if mine is not None:
            if post[0] in mine["postList"]:
                return None, Outcome(NOOP, f"{who} 在 {group.name} 里已经有岗位「{post[1]}」，无需修改。")
            mine["postList"].append(post[0])
            return Plan(staff, group, post[0], post[1], "add_post", tuple(dtos), phone), None
        dtos.append({"groupId": group.group_id, "postList": [post[0]]})
        return Plan(staff, group, post[0], post[1], "add_group", tuple(dtos), phone), None

    # ------------------------------------------------------------------ step 1
    def prepare(self, staff: Staff, words: tuple[str, ...], ctx: Ctx, dry: bool = False, remove: bool = False
                ) -> tuple[Outcome, Plan | None]:
        dry = dry or self.dry_run
        base = self._base(ctx, dry)
        if not words:
            return Outcome(INVALID, "格式：添加 <内部员工手机号或工号> <组织或站点> <岗位>，如：添加 700509 BOS01 Station Sorter"), None
        try:
            group, post_text, bad = self.fleet._group_and_post_text(words)
            if bad:
                self.audit.log(event="not_found", detail=f"words={' '.join(words)[:60]}", **base)
                return bad, None
            detail = self.dms.get_detail(staff.user_id_str)
            phone, _err = validate_phone(str(detail.get("phoneNumber") or ""))
            if not phone:
                reason = f"工号 {staff.user_no} 的手机号读不出来（{detail.get('phoneNumber')!r}）"
                self.audit.log(event="escalate", target_user_no=staff.user_no, detail=reason, **base)
                return Outcome(ESCALATE, f"{reason}，已转人工处理。", reason), None
            staff = replace(staff, name=detail.get("userName") or staff.name, phone=detail.get("phoneNumber") or phone)
            if str(detail.get("status", "")) != ACTIVE:
                self.audit.log(event="inactive", target_user_no=staff.user_no, **base)
                return Outcome(INVALID, f"{self._who(staff)} 已离职，不能修改。"), None
            if remove:
                mine = next((d for d in _dtos(detail) if int(d["groupId"]) == group.group_id), None)
                if mine is None:
                    return Outcome(NOOP, f"{self._who(staff)} 不在 {group.name} 里，无需移除。"), None
                post, cands, bad = self.fleet._find_held_post(group, post_text, set(mine["postList"]), self._who(staff))
                if cands:
                    return Outcome(INVALID, f"{self._who(staff)} 在 {group.name} 里有多个含「{post_text}」的岗位："
                                            f"{'、'.join(n for _, n in cands)}，请写完整名称。"), None
            else:
                post, bad = self.fleet._find_post(group, post_text)
            if bad:
                self.audit.log(event="noop" if bad.kind == NOOP else "not_found", target_user_no=staff.user_no,
                               detail=f"post={post_text[:40]}", **base)
                return bad, None
            plan, bad = self._plan(detail, staff, group, post, phone, remove)
            if bad:
                self.audit.log(event="noop" if bad.kind == NOOP else "refused", target_user_no=staff.user_no,
                               detail=f"{group.name}/{post[1]}", **base)
                return bad, None
        except DmsAuthError as e:
            return self.fleet._auth(e, base), None
        except DmsError as e:
            log.exception("DMS error")
            self.audit.log(event="dms_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e)), None
        self.audit.log(event="prepared", target_user_no=staff.user_no, detail=f"{group.name}/{post[1]} {plan.kind}", **base)
        return Outcome(CONFIRM, f"{group.name} · {post[1]}"), plan

    # ------------------------------------------------------------------ step 2
    @per_user
    def execute(self, user_id_str: str, group_id: int, post_id: int, phone: str, dry: bool, ctx: Ctx,
                remove: bool = False) -> Outcome:
        dry = dry or self.dry_run
        base = self._base(ctx, dry, phone=phone)
        user_no = ""
        try:
            group = next((g for g in self.dms.list_groups() if g.group_id == group_id), None)
            post = next(((p, n) for p, n, _c in self.dms.group_posts(group_id) if p == post_id), None) if group else None
            if not (group and post):
                return Outcome(NOTFOUND, "组织或岗位已不存在，或你无权分配该岗位，请重新发起。")
            detail = self.dms.get_detail(user_id_str)
            user_no = str(detail.get("userNo", ""))
            if not same_phone(detail.get("phoneNumber", ""), phone) or str(detail.get("status", "")) != ACTIVE:
                self.audit.log(event="escalate", target_user_no=user_no, detail="detail changed since card", **base)
                return Outcome(ESCALATE, "员工信息与确认时不一致（手机号或在职状态变了），已转人工处理。",
                               f"工号 {user_no}：确认后员工详情的手机号或状态变化")
            staff = Staff("internal", user_id_str, user_no, detail.get("userName") or "", "", "", "",
                          str(detail.get("status", "")), job_number=str(detail.get("jobNumber") or ""))
            plan, bad = self._plan(detail, staff, group, post, phone, remove)
            if bad:
                self.audit.log(event="noop" if bad.kind == NOOP else "refused", target_user_no=user_no,
                               detail=f"{group.name}/{post[1]}", **base)
                return bad
            what = f"{group.name}/{post[1]} {plan.kind}"
            if dry:
                self.audit.log(event="dry_run", target_user_no=user_no, detail=what, **base)
                return Outcome(DRY, f"[试运行] {self._who(staff)} 将{_describe(plan)}，未写入 DMS。")
            self.audit.log(event="attempt", target_user_no=user_no, detail=what, **base)        # log BEFORE writing
            self.dms.update_internal_groups(detail, list(plan.dtos))
            after = self.dms.get_detail(user_id_str)
            mine = next((g for g in after.get("baseUserGroupsInfoVOS") or [] if int(g["groupId"]) == group_id), None)
            has = mine is not None and post_id in (mine.get("postList") or [])
            if has == remove:
                reason = "保存后员工详情里的组织/岗位与预期不符"
                self.audit.log(event="verify_failed", target_user_no=user_no, detail=reason, **base)
                return Outcome(ESCALATE, f"工号 {user_no} 修改未生效，已转人工处理。", reason)
            self.audit.log(event="ok", target_user_no=user_no, detail=what, **base)
            current = self.fleet._current(after)
            text = (f"{self._who(staff)} 已{_describe(plan, done=True)}。\n"
                    "（内部员工的修改不能用「撤回」，要改回请再发一条移除 / 添加。）\n\n"
                    f"该员工目前的组织/岗位：\n{current}")
            return InternalDone(DONE, text, card=done_card(plan, staff, current, ctx.requester))
        except DmsAuthError as e:
            return self.fleet._auth(e, base)
        except DmsError as e:
            self.audit.log(event="dms_error", target_user_no=user_no, detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e))
        except Exception as e:  # noqa: BLE001 - must reach the owner
            log.exception("unhandled error")
            try:
                self.audit.log(event="error", target_user_no=user_no, detail=repr(e), **base)
            except Exception:  # noqa: BLE001
                log.exception("audit also failed")
            return Outcome(ESCALATE, "机器人内部错误，已转人工处理。", repr(e))


def confirm_card(plan: Plan, ctx: Ctx, dry: bool, nonce: str) -> dict:
    s = plan.staff
    body = (f"**内部员工**：{s.name or s.name_masked}（工号 {s.job_number or s.user_no}）\n**手机**：{s.phone or plan.phone}\n"
            f"**现有组织**：{s.group_names or '-'}\n**现有岗位**：{s.post_name or '-'}\n\n"
            f"**将{_describe(plan)}**")
    tail = "确认后写入 DMS。内部员工的修改**不能用「撤回」**，要改回需要再发一条移除 / 添加。"
    if plan.remove:
        tail = "移除后该员工将失去这个岗位对应的权限，请核对无误再确认。\n" + tail
    if dry:
        tail = "**【试运行】点确认只预览，不会写入 DMS。**\n" + tail
    card = {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "内部员工：" + ("移除岗位" if plan.remove else "添加组织 / 岗位")},
                       "template": "red" if plan.remove else "orange"},
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": f"{body}\n\n{tail}"}},
                {"tag": "action", "actions": [{
                    "tag": "button", "type": "danger",
                    "text": {"tag": "plain_text", "content": "确认移除" if plan.remove else "确认添加"},
                    "value": {"act": ACT, "requester": ctx.requester, "uid": s.user_id_str, "gid": plan.group.group_id,
                              "pid": plan.post_id, "phone": plan.phone, "dry": dry, "nonce": nonce, "rm": plan.remove}}]}]}
    return with_cancel(card, ctx.requester, ACT, nonce)


def done_card(plan: Plan, staff: Staff, current: str, requester: str) -> dict:
    """Result card: what was added / removed is the first, biggest thing on it; the employee's present list marks that line."""
    rm = plan.remove
    kind = KIND.get(plan.group.type, "组织")
    lines = []
    for ln in current.splitlines():
        lines.append(("👉 **" + ln.lstrip("· ").strip() + "**") if plan.group.name in ln else ln)
    head = ("➖ 已移除岗位" if rm else "➕ 已添加岗位")
    if plan.kind == "add_group":
        head = "➕ 已加入组织并添加岗位"
    body = (f"<at id={requester}></at>\n\n**{head}：{plan.post_name}**\n**{kind}：{plan.group.name}**\n\n"
            f"员工：{staff.name or staff.name_masked}　工号 {staff.job_number or staff.user_no}\n\n"
            f"**修改后该员工的组织 / 岗位**\n" + "\n".join(lines))
    return {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": ("✅ 内部员工：已移除岗位" if rm else "✅ 内部员工：已添加岗位")},
                       "template": "violet" if rm else "green"},
            "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": body}},
                         {"tag": "note", "elements": [{"tag": "plain_text", "content":
                          "内部员工的修改不能用「撤回」，要改回请再发一条移除 / 添加。"}]}]}
