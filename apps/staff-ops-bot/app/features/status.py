"""Feature: change an external employee's on-job status (在职 / 离职).

Two steps like the other write features: prepare() finds exactly one person and shows a confirm card, execute() (after
the requester clicked 确认) re-reads the record and writes. run() = both steps in one go (kept for scripts and tests).

Outcomes: DONE (changed + verified) | NOOP (already there) | DRY (preview) | CONFIRM (card) |
INVALID / NOTFOUND (requester re-checks) | ESCALATE (anomaly -> owner).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, replace

from ..core.audit import Audit
from ..core.parallel import SKIPPED, WRITE_WORKERS, run_all
from ..core.card import with_cancel
from ..core.dms import per_user, LEFT, STATUS_NAME, DmsAuthError, DmsClient, DmsError, DmsRateLimited, Staff, same_phone
from ..core.outcome import (CONFIRM, DENIED, DONE, DRY, ESCALATE, INVALID, NOOP, NOTFOUND, TOKEN_HELP, Ctx,
                            Outcome)
from ..core.security import validate_phone

log = logging.getLogger(__name__)
FEATURE = "status"


@dataclass(frozen=True)
class Plan:
    staff: Staff
    phone: str
    from_status: str
    to_status: str
    name: str                    # real name from the detail record
    task_line: str = ""          # card warning about his 派送任务 ("" = none / unknown)
    others: tuple = ()           # his OTHER accounts with the same phone that are not in the target status (lines of text)


MAX_BATCH = 20
_STOP = ("DMS 登录已失效", "DMS 提示请求过于频繁", "DMS 调用失败", "机器人内部错误")


@dataclass(frozen=True)
class BatchPlan:
    plans: tuple                 # of Plan
    problems: tuple              # of str


class StatusService:
    def __init__(self, dms: DmsClient, audit: Audit, global_dry_run: bool):
        self.dms, self.audit, self.global_dry_run = dms, audit, global_dry_run
        self.undo = None                      # UndoStore, set by the bot: a snapshot is taken before every write
        self.tasks = None                     # TaskBackup, set by the bot: his 派送任务 are copied before 离职

    def _base(self, ctx: Ctx, status: str, dry: bool) -> dict:
        return dict(feature=FEATURE, requester=ctx.requester, chat_id=ctx.chat_id,
                    message_id=ctx.message_id, to_status=status, dry_run=dry)

    @staticmethod
    def _who(staff: Staff, name: str) -> str:
        return f"员工ID {staff.user_no}（{name or staff.name_masked} · {staff.post_name} · {staff.group_names}）"

    def _others(self, phone: str, uid: str, status: str) -> tuple[str, ...]:
        """One person can have several accounts with the same phone. The ones other than `uid` that are NOT in the target status
        are listed so nobody believes the person is done when only one of his accounts was changed. Never raises."""
        try:
            return tuple(f"员工ID {s.user_no}（{s.post_name or '-'} · {s.group_names or '-'}）现在是「{STATUS_NAME.get(s.status, s.status)}」"
                         for s in self.dms.search_external_by_phone(phone)
                         if s.user_id_str != uid and s.status != status)
        except Exception:  # noqa: BLE001
            log.exception("sibling account lookup failed")
            return ()

    @staticmethod
    def _others_note(others: tuple) -> str:
        return ("\n⚠️ 同一个手机号还有别的账号，这次没有处理：" + "；".join(others) + "。需要的话请单独对它们操作。") if others else ""

    # ------------------------------------------------------------------ step 1
    def prepare(self, raw_phone: str, status: str, ctx: Ctx, force_dry: bool = False,
                log_prepared: bool = False, staff: Staff | None = None) -> tuple[Outcome, Plan | None]:
        dry = force_dry or self.global_dry_run
        base = self._base(ctx, status, dry)
        phone, err = validate_phone(raw_phone)
        if not phone:
            self.audit.log(event="invalid_phone", phone=raw_phone, detail=err, **base)
            return Outcome(INVALID, err), None
        base["phone"] = phone
        target, user_no = STATUS_NAME[status], ""
        try:
            # `staff`: the person was already pinned down by his 员工ID; never look him up again by phone (a reused number
            # can belong to an older, different account)
            found = [staff] if staff is not None else self.dms.search_external_by_phone(phone)
            if not found:
                self.audit.log(event="not_found", **base)
                return Outcome(NOTFOUND, f"{phone} 不存在，请核对手机号后重发。"), None
            if len(found) > 1:                    # one person, several accounts with this phone
                todo = [c for c in found if c.status != status]
                if not todo:
                    ids = "、".join(c.user_no for c in found)
                    self.audit.log(event="noop", detail=f"all {len(found)} accounts already {target}", **base)
                    return Outcome(NOOP, f"这个手机号下的 {len(found)} 个账号（员工ID {ids}）都已经是「{target}」，无需修改。"), None
                if len(todo) > 1:
                    ids = "、".join(c.user_no for c in todo)
                    self.audit.log(event="ambiguous", detail=f"{len(todo)} accounts to change", **base)
                    return Outcome(INVALID, f"这个手机号下有 {len(todo)} 个账号都还不是「{target}」（员工ID {ids}）。"
                                            f"请发员工ID指定，或一起改：{('离职' if status == LEFT else '在职')} {', '.join(c.user_no for c in todo)}"), None
                found = todo                      # the others are already there: change this one, and say so
            staff = found[0]
            user_no = staff.user_no
            detail = self.dms.get_detail(staff.user_id_str)
            name = detail.get("userName") or ""
            if not same_phone(detail.get("phoneNumber", ""), phone):
                reason = "详情中的手机号与查询手机号不一致"
                self.audit.log(event="escalate", target_user_no=user_no, detail=reason, **base)
                return Outcome(ESCALATE, f"{reason}，已转人工处理。", reason), None
            current = str(detail.get("status", ""))
            base["from_status"] = current
            if current == status:
                self.audit.log(event="noop", target_user_no=user_no, **base)
                return Outcome(NOOP, f"{self._who(staff, name)} 已经是「{target}」，无需修改。"
                               + self._others_note(self._others(phone, staff.user_id_str, status))), None
            if log_prepared:
                self.audit.log(event="prepared", target_user_no=user_no, **base)
            line = self.tasks.preview("离职", int(detail.get("userId") or 0))[0] if self.tasks and status == LEFT else ""
            return Outcome(CONFIRM, ""), Plan(staff, phone, current, status, name, line,
                                              self._others(phone, staff.user_id_str, status))
        except Exception as e:  # noqa: BLE001
            return self._fail(e, base, user_no), None

    def prepare_batch(self, phones, status: str, ctx: Ctx, force_dry: bool = False, pinned: dict | None = None) -> tuple[Outcome, "BatchPlan | None"]:
        """`phones`: phone numbers (employee numbers already turned into phones by the caller). Each is checked like a single
        request; the ones that will change go on one card, the rest are listed with the reason."""
        phones = list(dict.fromkeys(phones))
        if len(phones) > MAX_BATCH:
            return Outcome(INVALID, f"一次最多 {MAX_BATCH} 个人，你发了 {len(phones)} 个，请分批。"), None
        plans, problems, seen = [], [], set()
        results = run_all(phones, lambda ph: self.prepare(ph, status, ctx, force_dry, staff=(pinned or {}).get(ph)))      # a few people at a time
        for ph, (out, plan) in zip(phones, results):
            if out.kind == CONFIRM and plan:
                if plan.staff.user_id_str in seen:
                    problems.append(f"{ph}：和前面是同一个人，只算一次")
                    continue
                seen.add(plan.staff.user_id_str)
                plans.append(plan)
                continue
            problems.append(f"{ph}：{out.text}")
        if not plans:
            return Outcome(INVALID, "没有可以执行的人：\n" + "\n".join(f"· {x}" for x in problems)), None
        return Outcome(CONFIRM, ""), BatchPlan(tuple(plans), tuple(problems))

    def execute_batch(self, items, status: str, force_dry: bool, ctx: Ctx, progress=None) -> Outcome:
        """`items`: (user_id_str, phone) from the card; each goes through `execute` (re-read, task backup, snapshot, verify)."""
        if status not in STATUS_NAME:
            return Outcome(INVALID, "请求内容不合法，没有修改。")
        done, same, failed, skipped, notes, stop = [], [], [], [], [], False
        target = STATUS_NAME[status]
        items = list(items)[:MAX_BATCH]
        tick = progress or (lambda *_a: None)
        def one(item):
            uid, phone = item
            return self.execute(str(uid), str(phone), status, force_dry, ctx)

        def stops(out) -> bool:
            return out.kind in (ESCALATE, DENIED) and out.text.startswith(_STOP)

        def progress_now(_n, res):
            fin = [r for r in res if r is not SKIPPED]
            ok = sum(1 for r in fin if r.kind in (DONE, DRY, NOOP))
            tick(ok, len(fin) - ok, len(items), "·")
        results = run_all(items, one, WRITE_WORKERS, stop=stops, on_done=progress_now)         # a few at a time; DMS trouble stops the rest
        for (uid, phone), out in zip(items, results):
            if out is SKIPPED:
                skipped.append(str(phone))
                continue
            line = out.text.replace("\n", " ")
            if out.kind in (DONE, DRY):
                done.append(line)
            elif out.kind == NOOP:
                same.append(line)
            else:
                failed.append(line)
                if out.owner_note:
                    notes.append(out.owner_note)
        tick(len(done) + len(same), len(failed) + len(skipped), len(items), "")
        head = (f"批量改为「{target}」：成功 {len(done)} 人" + (f"，无需修改 {len(same)} 人" if same else "")
                + (f"，失败 {len(failed)} 人" if failed else "") + (f"，未处理 {len(skipped)} 人" if skipped else "") + "。")
        lines = [head] + [f"✅ {x}" for x in done] + [f"➖ {x}" for x in same] + [f"⚠️ {x}" for x in failed] + \
                [f"⏸ {x}：没有处理（前面 DMS 出了问题），请稍后重发" for x in skipped]
        if done:
            lines.append("每个人都可以单独撤回：发「撤回 <手机号>」。")
        text = "\n".join(lines)
        if failed or skipped:
            return Outcome(ESCALATE, text, "\n".join(notes) or "批量改在职状态有失败")
        return Outcome(DONE, text)

    # ------------------------------------------------------------------ step 2
    @per_user
    def execute(self, user_id_str: str, phone: str, status: str, force_dry: bool, ctx: Ctx) -> Outcome:
        """Re-reads the record (the card may be old), then previews or writes and verifies."""
        dry = force_dry or self.global_dry_run
        base = self._base(ctx, status, dry)
        base["phone"] = phone
        target, user_no = STATUS_NAME[status], ""
        try:
            detail = self.dms.get_detail(user_id_str)
            user_no = str(detail.get("userNo", ""))
            name = detail.get("userName") or ""
            who = self._who_line(user_id_str, phone, user_no, name)
            if not same_phone(detail.get("phoneNumber", ""), phone):
                reason = "详情中的手机号与确认时不一致"
                self.audit.log(event="escalate", target_user_no=user_no, detail=reason, **base)
                return Outcome(ESCALATE, f"{reason}，已转人工处理。", reason)
            current = str(detail.get("status", ""))
            base["from_status"] = current
            if current == status:
                self.audit.log(event="noop", target_user_no=user_no, **base)
                return Outcome(NOOP, f"{who} 已经是「{target}」，无需修改。"
                               + self._others_note(self._others(phone, user_id_str, status)))
            frm = STATUS_NAME.get(current, current)
            if dry:
                self.audit.log(event="dry_run", target_user_no=user_no, **base)
                return Outcome(DRY, f"[试运行] {who} 将由「{frm}」改为「{target}」，未写入 DMS。")

            if self.tasks and status == LEFT:          # 离职: his tasks may vanish from his list, copy them first
                try:
                    n_tasks, n_way = self.tasks.save(FEATURE, ctx.requester, detail, f"{frm} → {target}")
                except Exception as e:  # noqa: BLE001
                    self.audit.log(event="task_backup_failed", target_user_no=user_no, detail=repr(e)[:200], **base)
                    return Outcome(ESCALATE, f"{who} 名下的任务没能先备份，所以没有做任何修改。请稍后重试，仍不行请找 IT。",
                                   f"task backup failed: {e!r}"[:300])
                self.audit.log(event="task_backup", target_user_no=user_no, detail=f"tasks={n_tasks} waybills={n_way}", **base)
            # Log BEFORE writing: if the audit store is broken we refuse to change DMS.
            self.audit.log(event="attempt", target_user_no=user_no, **base)
            sid = self.undo.snapshot(FEATURE, ctx.requester, user_id_str, detail, f"{frm} → {target}") if self.undo else None
            try:
                self.dms.update_external(detail, status)
            except Exception:
                if sid:
                    self.undo.failed(sid)
                raise
            after_detail = self.dms.get_detail(user_id_str)
            if sid:
                self.undo.applied(sid, after_detail)
            after = str(after_detail.get("status", ""))
            if after != status:
                reason = f"保存后状态仍为 {after}，与预期 {status} 不符"
                self.audit.log(event="verify_failed", target_user_no=user_no, detail=reason, **base)
                return Outcome(ESCALATE, f"员工ID {user_no} 修改未生效，已转人工处理。", reason)
            self.audit.log(event="ok", target_user_no=user_no, **base)
            return Outcome(DONE, f"{who} 已由「{frm}」改为「{target}」。"
                           + self._others_note(self._others(phone, user_id_str, status)))
        except Exception as e:  # noqa: BLE001
            return self._fail(e, base, user_no)

    def run(self, raw_phone: str, status: str, force_dry: bool, ctx: Ctx) -> Outcome:
        out, plan = self.prepare(raw_phone, status, ctx, force_dry)
        if out.kind != CONFIRM or plan is None:
            return out
        return self.execute(plan.staff.user_id_str, plan.phone, status, force_dry, ctx)

    def _who_line(self, user_id_str: str, phone: str, user_no: str, name: str) -> str:
        """'员工ID · 姓名 · 岗位 · 站点' so a wrong person is noticed; the names come from the search record."""
        try:
            hit = next((s for s in self.dms.search_external_by_phone(phone) if s.user_id_str == user_id_str), None)
        except DmsAuthError:
            raise
        except DmsError:
            hit = None
        if hit:
            return self._who(hit, name)
        return f"员工ID {user_no}（{name}）"

    # ------------------------------------------------------------------ errors
    def _fail(self, e: Exception, base: dict, user_no: str) -> Outcome:
        if isinstance(e, DmsRateLimited):
            self.audit.log(event="dms_rate_limited", target_user_no=user_no, **base)
            return Outcome(DENIED, "DMS 提示请求过于频繁，请稍后再试。")
        if isinstance(e, DmsAuthError):
            self.audit.log(event="auth_error", target_user_no=user_no, detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 登录已失效，已通知管理员，请稍后再试。", f"DMS token 失效/无权限：{e}\n{TOKEN_HELP}")
        if isinstance(e, DmsError):
            log.exception("DMS error")
            self.audit.log(event="dms_error", target_user_no=user_no, detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e))
        log.exception("unhandled error")
        try:
            self.audit.log(event="error", target_user_no=user_no, detail=repr(e), **base)
        except Exception:  # noqa: BLE001
            log.exception("audit also failed")
        return Outcome(ESCALATE, "机器人内部错误，已转人工处理。", repr(e))


def confirm_card(plan: Plan, ctx: Ctx, dry: bool, nonce: str) -> dict:
    s, to = plan.staff, plan.to_status
    frm, target = STATUS_NAME.get(plan.from_status, plan.from_status), STATUS_NAME[to]
    body = (f"**员工**：{plan.name or s.name_masked}（员工ID {s.user_no}，外部员工）\n**手机**：{plan.phone}\n"
            f"**站点/组织**：{s.group_names or '-'}\n**岗位**：{s.post_name or '-'}\n\n"
            f"**在职状态：{frm} → {target}**")
    if plan.task_line:
        body += "\n\n" + plan.task_line
    if plan.others:
        body += "\n\n⚠️ **同一个手机号还有别的账号，不会被修改：**\n" + "\n".join(f"· {x}" for x in plan.others)
    tail = "确认后写入 DMS。"
    if dry:
        tail = "**【试运行】点确认只预览，不会写入 DMS。**\n" + tail
    card = {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": f"改为{target}"},
                       "template": "red" if to == "1" else "green"},
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": f"{body}\n\n{tail}"}},
                {"tag": "action", "actions": [{
                    "tag": "button", "type": "danger" if to == "1" else "primary",
                    "text": {"tag": "plain_text", "content": f"确认改为{target}"},
                    "value": {"act": "status", "requester": ctx.requester, "uid": s.user_id_str,
                              "phone": plan.phone, "to": to, "dry": dry, "nonce": nonce}}]}]}
    return with_cancel(card, ctx.requester, "status", nonce)


def confirm_card_batch(plan: BatchPlan, ctx: Ctx, dry: bool, nonce: str) -> dict:
    to = plan.plans[0].to_status
    target = STATUS_NAME[to]
    people = "\n".join(f"· 员工ID {p.staff.user_no}（{p.name or p.staff.name_masked} · {p.phone} · {p.staff.post_name or '-'} · "
                       f"{p.staff.group_names or '-'}）" for p in plan.plans)
    body = f"**批量改为「{target}」，共 {len(plan.plans)} 人：**\n{people}"
    tasks = [p.task_line for p in plan.plans if p.task_line]
    if tasks:
        body += "\n\n" + "\n".join(tasks)
    others = [f"{p.phone} 还有：{x}" for p in plan.plans for x in p.others]
    if others:
        body += "\n\n⚠️ **同一个手机号还有别的账号，不会被修改：**\n" + "\n".join(f"· {x}" for x in others)
    if plan.problems:
        body += "\n\n**不会处理的（请核对）：**\n" + "\n".join(f"· {x}" for x in plan.problems)
    tail = "确认后逐个写入 DMS（每人都先备份、存档）；每个人都可以单独发「撤回 <手机号>」改回。"
    if dry:
        tail = "**【试运行】点确认只预览，不会写入 DMS。**\n" + tail
    card = {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": f"批量改为{target}"}, "template": "red" if to == "1" else "green"},
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": f"{body}\n\n{tail}"}},
                {"tag": "action", "actions": [{
                    "tag": "button", "type": "danger" if to == "1" else "primary",
                    "text": {"tag": "plain_text", "content": f"确认 {len(plan.plans)} 人改为{target}"},
                    "value": {"act": "status_batch", "requester": ctx.requester, "to": to, "dry": dry, "nonce": nonce,
                              "items": [[p.staff.user_id_str, p.phone] for p in plan.plans]}}]}]}
    return with_cancel(card, ctx.requester, "status_batch", nonce)
