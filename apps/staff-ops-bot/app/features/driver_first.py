"""Feature: put the Driver post FIRST in a driver's post list inside one organisation (HAR: 外部员工 driver 角色放到最前面).

DMS shows a person's posts of an organisation in the order of `postList`; the 外部员工管理 page lets an operator drag Driver to
the front and saves with the usual externalStaffUserUpdate. The same thing here, in the order the requester described:
  1. archive what he holds in that organisation (audit "attempt" row lists the posts before / after, and the usual undo
     snapshot is taken: 撤回 puts the old order back),
  2. Driver first (added if he did not have it), 3. his other posts behind it in their old order.
It is ONE write (the page also sends one request), so nobody is ever left without posts. Two steps, as everywhere:
prepare() builds a confirm card, execute() (after the click) re-reads, writes and checks that Driver really is first.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from ..core.audit import Audit
from ..core.card import with_cancel
from ..core.dms import per_user, ACTIVE, DmsAuthError, DmsError, Group, Staff, same_phone
from ..core.outcome import CONFIRM, DONE, DRY, ESCALATE, INVALID, NOOP, NOTFOUND, Ctx, Outcome
from .fleet_add import FleetService, KIND, _dtos

log = logging.getLogger(__name__)
FEATURE = "fleet_add"
ACT = "driver_first"
USAGE = "格式：driver置顶 <手机号或员工ID> [组织或车队]（他只有一个组织时可以不写组织），如：driver置顶 7725550001 LDJ-M88"


@dataclass(frozen=True)
class FirstPlan:
    staff: Staff
    group: Group
    driver_id: int
    before: tuple[str, ...]         # post names in his current order
    after: tuple[str, ...]          # post names in the new order
    added: bool                     # Driver was not among his posts and is added
    dtos: tuple[dict, ...]
    phone: str


def _names(posts, ids) -> list[str]:
    by = {p: n for p, n, _c in posts}
    return [by.get(int(i), str(i)) for i in ids]


class DriverFirstService:
    def __init__(self, fleet: FleetService, dry_run: bool):
        self.fleet, self.dms, self.audit, self.dry_run = fleet, fleet.dms, fleet.audit, dry_run

    def _base(self, ctx: Ctx, dry: bool, **kw) -> dict:
        return self.fleet._base(ctx, dry, **kw)

    def _plan(self, detail: dict, staff: Staff, group: Group, phone: str) -> tuple[FirstPlan | None, Outcome | None]:
        posts = self.dms.group_posts(group.group_id)
        driver = next(((p, n) for p, n, c in posts if n.strip().casefold() == "driver"), None)
        who = f"员工ID {staff.user_no}（{staff.name or staff.name_masked}）"
        if driver is None:
            return None, Outcome(NOTFOUND, f"{group.name} 下没有你可分配的「Driver」岗位，无法置顶。")
        dtos = _dtos(detail)
        mine = next((d for d in dtos if int(d["groupId"]) == group.group_id), None)
        if mine is None:
            return None, Outcome(INVALID, f"{who} 不在 {group.name} 里。请先用「添加 {phone} {group.name} Driver」加入，再置顶。")
        old = [int(p) for p in mine["postList"]]
        new = [driver[0]] + [p for p in old if p != driver[0]]
        if new == old:
            return None, Outcome(NOOP, f"{who} 在 {group.name} 里 Driver 已经排在最前面，无需修改。")
        mine["postList"] = new
        return FirstPlan(staff, group, driver[0], tuple(_names(posts, old)), tuple(_names(posts, new)),
                         driver[0] not in old, tuple(dtos), phone), None

    # ------------------------------------------------------------------ step 1
    def prepare(self, raw_phone: str, words: tuple[str, ...], ctx: Ctx, dry: bool = False) -> tuple[Outcome, FirstPlan | None]:
        dry = dry or self.dry_run
        base = self._base(ctx, dry)
        try:
            group = None
            if words:
                group, _rest, bad = self.fleet._group_and_post_text(words)
                if bad:
                    self.audit.log(event="not_found", detail=f"words={' '.join(words)[:60]}", **base)
                    return bad, None
            loaded, bad = self.fleet._load_staff(raw_phone, base)
            if bad:
                return bad, None
            staff, detail, phone = loaded
            if group is None:                         # no organisation written: his only one is meant; several = ask which
                held = _dtos(detail)
                by_id = {g.group_id: g for g in self.dms.list_groups()}
                names = [by_id[int(d["groupId"])] for d in held if int(d["groupId"]) in by_id]
                who = f"员工ID {staff.user_no}（{staff.name or staff.name_masked}）"
                if not names:
                    return Outcome(INVALID, f"{who} 不在任何组织里，没有可以置顶的。"), None
                if len(names) > 1:
                    return Outcome(INVALID, f"{who} 在 {len(names)} 个组织里（{'、'.join(g.name for g in names)}），请写明要置顶哪个组织：driver置顶 {phone} <组织>"), None
                group = names[0]
            plan, bad = self._plan(detail, staff, group, phone)
            if bad:
                self.audit.log(event="noop" if bad.kind == NOOP else "refused", target_user_no=staff.user_no,
                               detail=f"{group.name} driver first", **base)
                return bad, None
        except DmsAuthError as e:
            return self.fleet._auth(e, base), None
        except DmsError as e:
            log.exception("DMS error")
            self.audit.log(event="dms_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e)), None
        self.audit.log(event="prepared", target_user_no=staff.user_no, detail=f"{group.name} driver first", **base)
        return Outcome(CONFIRM, f"{group.name} · Driver 置顶"), plan

    # ------------------------------------------------------------------ step 2
    @per_user
    def execute(self, user_id_str: str, group_id: int, phone: str, dry: bool, ctx: Ctx) -> Outcome:
        dry = dry or self.dry_run
        base = self._base(ctx, dry, phone=phone)
        user_no = ""
        try:
            group = next((g for g in self.dms.list_groups() if g.group_id == group_id), None)
            if not group:
                return Outcome(NOTFOUND, "组织已不存在，请重新发起。")
            detail = self.dms.get_detail(user_id_str)
            user_no = str(detail.get("userNo", ""))
            if not same_phone(detail.get("phoneNumber", ""), phone) or str(detail.get("status", "")) != ACTIVE:
                self.audit.log(event="escalate", target_user_no=user_no, detail="detail changed since card", **base)
                return Outcome(ESCALATE, "员工信息与确认时不一致（手机号或在职状态变了），已转人工处理。",
                               f"员工ID {user_no}：确认后员工详情的手机号或状态变化")
            staff = Staff("external", user_id_str, user_no, detail.get("userName") or "", "", "", "", str(detail.get("status", "")))
            plan, bad = self._plan(detail, staff, group, phone)
            if bad:
                self.audit.log(event="noop" if bad.kind == NOOP else "refused", target_user_no=user_no,
                               detail=f"{group.name} driver first", **base)
                return bad
            what = f"{group.name} driver first: {list(plan.before)} -> {list(plan.after)}"      # the archive of the old order
            if dry:
                self.audit.log(event="dry_run", target_user_no=user_no, detail=what, **base)
                return Outcome(DRY, f"[试运行] 员工ID {user_no} 将把 {group.name} 里的 Driver 排到最前面："
                                    f"{' → '.join(plan.after)}，未写入 DMS。")
            self.audit.log(event="attempt", target_user_no=user_no, detail=what, **base)        # log BEFORE writing
            after = self.fleet._save(ctx, user_id_str, detail, what,
                                     lambda: self.dms.update_external_groups(detail, list(plan.dtos)))
            mine = next((g for g in after.get("baseUserGroupsInfoVOS") or [] if int(g["groupId"]) == group_id), None)
            got = [int(p) for p in (mine.get("postList") or [])] if mine else []
            want = [int(p) for d in plan.dtos if int(d["groupId"]) == group_id for p in d["postList"]]
            if got != want:
                reason = f"保存后 {group.name} 的岗位顺序与预期不符（现在 {got}，应为 {want}）"
                self.audit.log(event="verify_failed", target_user_no=user_no, detail=reason, **base)
                return Outcome(ESCALATE, f"员工ID {user_no} 修改未生效（岗位顺序没变成预期），已转人工处理。", reason)
            self.audit.log(event="ok", target_user_no=user_no, detail=what, **base)
            return Outcome(DONE, f"员工ID {user_no}（{staff.name or staff.name_masked}）已把 {group.name} 里的 Driver 置顶"
                                 f"{'（原来没有 Driver，已添加）' if plan.added else ''}。\n"
                                 f"顺序：{' → '.join(plan.after)}\n\n该员工目前的组织/岗位：\n{self.fleet._current(after)}")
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


def confirm_card(plan: FirstPlan, ctx: Ctx, dry: bool, nonce: str) -> dict:
    s = plan.staff
    kind = KIND.get(plan.group.type, "组织")
    body = (f"**员工**：{s.name or s.name_masked}（员工ID {s.user_no}，外部员工）\n**手机**：{s.phone or plan.phone}\n\n"
            f"**{kind} {plan.group.name}：把 Driver 排到最前面**" + ("（他现在没有 Driver，会先加上）" if plan.added else "") + "\n"
            f"现在的顺序：{' → '.join(plan.before)}\n**修改后：{' → '.join(plan.after)}**\n\n"
            "其他岗位不变，只调整顺序；改前的顺序已记入审计，改错了可发「撤回」。")
    tail = "确认后写入 DMS。"
    if dry:
        tail = "**【试运行】点确认只预览，不会写入 DMS。**\n" + tail
    card = {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "Driver 岗位置顶"}, "template": "orange"},
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": f"{body}\n\n{tail}"}},
                {"tag": "action", "actions": [{
                    "tag": "button", "type": "danger", "text": {"tag": "plain_text", "content": "确认置顶"},
                    "value": {"act": ACT, "requester": ctx.requester, "uid": s.user_id_str, "gid": plan.group.group_id,
                              "phone": plan.phone, "dry": dry, "nonce": nonce}}]}]}
    return with_cancel(card, ctx.requester, ACT, nonce)
