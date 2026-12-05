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
        return f"工号 {staff.user_no}（{name or staff.name_masked} · {staff.post_name} · {staff.group_names}）"

    # ------------------------------------------------------------------ step 1
    def prepare(self, raw_phone: str, status: str, ctx: Ctx, force_dry: bool = False,
                log_prepared: bool = False) -> tuple[Outcome, Plan | None]:
        dry = force_dry or self.global_dry_run
        base = self._base(ctx, status, dry)
        phone, err = validate_phone(raw_phone)
        if not phone:
            self.audit.log(event="invalid_phone", phone=raw_phone, detail=err, **base)
            return Outcome(INVALID, err), None
        base["phone"] = phone
        target, user_no = STATUS_NAME[status], ""
        try:
            found = self.dms.search_external_by_phone(phone)
            if not found:
                self.audit.log(event="not_found", **base)
                return Outcome(NOTFOUND, f"{phone} 不存在，请核对手机号后重发。"), None
            if len(found) > 1:
                reason = f"匹配到 {len(found)} 个员工"
                self.audit.log(event="escalate", detail=reason, **base)
                return Outcome(ESCALATE, f"{reason}，已转人工处理。", reason), None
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
                return Outcome(NOOP, f"{self._who(staff, name)} 已经是「{target}」，无需修改。"), None
            if log_prepared:
                self.audit.log(event="prepared", target_user_no=user_no, **base)
            line = ""
            if self.tasks and status == LEFT:                  # copy his tasks while the card is built (kept even if cancelled)
                line, n_tasks, n_way, ok = self.tasks.preview(FEATURE, ctx.requester, detail, "在职 → 离职", "离职")
                if not ok:
                    self.audit.log(event="task_backup_failed", target_user_no=user_no, detail="at confirm card", **base)
                elif n_tasks:
                    self.audit.log(event="task_backup", target_user_no=user_no,
                                   detail=f"at confirm card tasks={n_tasks} waybills={n_way}", **base)
            return Outcome(CONFIRM, ""), Plan(staff, phone, current, status, name, line)
        except Exception as e:  # noqa: BLE001
            return self._fail(e, base, user_no), None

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
                return Outcome(NOOP, f"{who} 已经是「{target}」，无需修改。")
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
                return Outcome(ESCALATE, f"工号 {user_no} 修改未生效，已转人工处理。", reason)
            self.audit.log(event="ok", target_user_no=user_no, **base)
            return Outcome(DONE, f"{who} 已由「{frm}」改为「{target}」。")
        except Exception as e:  # noqa: BLE001
            return self._fail(e, base, user_no)

    def run(self, raw_phone: str, status: str, force_dry: bool, ctx: Ctx) -> Outcome:
        out, plan = self.prepare(raw_phone, status, ctx, force_dry)
        if out.kind != CONFIRM or plan is None:
            return out
        return self.execute(plan.staff.user_id_str, plan.phone, status, force_dry, ctx)

    def _who_line(self, user_id_str: str, phone: str, user_no: str, name: str) -> str:
        """'工号 · 姓名 · 岗位 · 站点' so a wrong person is noticed; the names come from the search record."""
        try:
            hit = next((s for s in self.dms.search_external_by_phone(phone) if s.user_id_str == user_id_str), None)
        except DmsAuthError:
            raise
        except DmsError:
            hit = None
        if hit:
            return self._who(hit, name)
        return f"工号 {user_no}（{name}）"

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
    body = (f"**员工**：{plan.name or s.name_masked}（工号 {s.user_no}，外部员工）\n**手机**：{plan.phone}\n"
            f"**站点/组织**：{s.group_names or '-'}\n**岗位**：{s.post_name or '-'}\n\n"
            f"**在职状态：{frm} → {target}**")
    if plan.task_line:
        body += "\n\n" + plan.task_line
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
