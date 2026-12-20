"""Feature: change a 司机 (external staff member)'s phone number.

Command: `<旧手机号> 改手机号 <新手机号>`  (spaces / dashes / parens ignored, see router.py).

DMS requires an SMS verification code before it accepts the new number: the 修改 dialog first
calls sendSmsCaptcha (which texts the code to the NEW phone, not the requester's), then sends
that code back as `phoneCaptcha` on externalStaffUserUpdate (HAR-verified). The bot has no way
to read that text message, so this is two messages:
  1. the command above: the bot finds the driver (active, external only), checks the new
     number isn't already someone else's, asks DMS to text a code to the new number, and asks
     the requester to relay that code back.
  2. "验证码 1234": the bot submits the pending change with that code.
Pending requests live in memory, keyed by (chat_id, requester), and expire after PENDING_TTL_S
so a stale request can't be confirmed much later with an unrelated code.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, replace
from typing import Callable

from ..core.audit import Audit
from ..core.dms import ACTIVE, DmsAuthError, DmsClient, DmsError, DmsRateLimited, same_phone
from ..core.card import with_cancel
from ..core.outcome import CONFIRM, DENIED, DONE, DRY, ESCALATE, INVALID, NOTFOUND, TOKEN_HELP, Ctx, Outcome
from ..core.security import mask_phone, validate_phone

log = logging.getLogger(__name__)
FEATURE = "change_phone"
PENDING_TTL_S = 600


@dataclass
class _Pending:
    expires_at: float
    user_id_str: str
    user_no: str
    old_phone: str
    new_phone: str
    detail: dict


@dataclass(frozen=True)
class Plan:
    """What the confirm card shows and what its button carries: nothing has been sent or written yet."""
    user_id_str: str
    user_no: str
    name: str
    old_phone: str
    new_phone: str


def confirm_card(plan: Plan, ctx: Ctx, nonce: str) -> dict:
    body = (f"**员工**：{plan.name}（员工ID {plan.user_no}，外部员工）\n**手机号**：{plan.old_phone} → **{plan.new_phone}**\n\n"
            f"点确认后，DMS 会向**新手机号 {plan.new_phone}** 发一条验证码短信，再请你回复「验证码 1234」才会真正修改。\n"
            "请先核对新手机号有没有打错：打错了短信会发给别人。")
    card = {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "改手机号：发送验证码"}, "template": "orange"},
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": body}},
                {"tag": "action", "actions": [{
                    "tag": "button", "type": "primary", "text": {"tag": "plain_text", "content": "确认并发送验证码"},
                    "value": {"act": "change_phone", "requester": ctx.requester, "uid": plan.user_id_str, "no": plan.user_no,
                              "old": plan.old_phone, "new": plan.new_phone, "nonce": nonce}}]}]}
    return with_cancel(card, ctx.requester, "change_phone", nonce)


def duplicate_card(new_phone: str, existing_phone: str, existing_no: str, existing_name: str = "", id_label: str = "工号") -> dict:
    """Lark interactive card: informational only, no buttons (nothing to confirm)."""
    holder = " ".join(x for x in (existing_name, existing_phone) if x)
    body = (f"**新手机号**：{new_phone}\n**已被占用**：{id_label} {existing_no}（{holder}）\n\n"
            "该手机号已经是另一名员工在用，无法修改，请核对后重新发起。")
    return {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "改手机号 - 无法修改"}, "template": "red"},
            "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": body}}]}


class ChangePhoneService:
    def __init__(self, dms: DmsClient, audit: Audit, *, dry_run: bool, now: Callable[[], float] = time.time):
        self.dms, self.audit, self.dry_run, self._now = dms, audit, dry_run, now
        self._pending: dict[tuple[str, str], _Pending] = {}
        self._lock = threading.Lock()

    def _base(self, ctx: Ctx, *, phone: str = "", target_user_no: str = "") -> dict:
        return dict(feature=FEATURE, requester=ctx.requester, chat_id=ctx.chat_id,
                    message_id=ctx.message_id, dry_run=self.dry_run, phone=phone, target_user_no=target_user_no)

    # ------------------------------------------------------------------ step 1
    def start(self, raw_old: str, raw_new: str, ctx: Ctx) -> tuple[Outcome, dict | None]:
        """prepare + send_code in one go (no confirm card). The bot itself asks for a confirmation in between."""
        out, card, plan = self.prepare(raw_old, raw_new, ctx)
        if out.kind != CONFIRM or plan is None:
            return out, card
        return self.send_code(plan, ctx), None

    def prepare(self, raw_old: str, raw_new: str, ctx: Ctx) -> tuple[Outcome, dict | None, Plan | None]:
        """Check everything that can be checked without sending anything. CONFIRM + a Plan = show the confirm card;
        `card` is only set for the "number already taken" case."""
        old, err = validate_phone(raw_old)
        if not old:
            self.audit.log(event="invalid_old_phone", detail=err, **self._base(ctx, phone=raw_old))
            return Outcome(INVALID, err), None, None
        new, err = validate_phone(raw_new)
        if not new:
            self.audit.log(event="invalid_new_phone", detail=err, **self._base(ctx, phone=old))
            return Outcome(INVALID, err), None, None
        if old == new:
            return Outcome(INVALID, "新旧手机号相同，无需修改。"), None, None
        base = self._base(ctx, phone=old)
        try:
            found = self.dms.search_external_by_phone(old)
            if not found:
                self.audit.log(event="not_found", **base)
                return Outcome(NOTFOUND, f"{old} 不存在，请核对手机号后重发。"), None, None
            if len(found) > 1:
                reason = f"匹配到 {len(found)} 个账号"
                self.audit.log(event="escalate", detail=reason, **base)
                return Outcome(ESCALATE, f"{reason}，已转人工处理。", reason), None, None
            staff = found[0]
            base = self._base(ctx, phone=old, target_user_no=staff.user_no)
            if staff.status != ACTIVE:
                self.audit.log(event="not_active", **base)
                return Outcome(DENIED, f"员工ID {staff.user_no} 当前不是在职状态，不能修改手机号。"), None, None
            detail = self.dms.get_detail(staff.user_id_str)
            if not same_phone(detail.get("phoneNumber", ""), old):
                reason = "详情中的手机号与查询手机号不一致"
                self.audit.log(event="escalate", detail=reason, **base)
                return Outcome(ESCALATE, f"{reason}，已转人工处理。", reason), None, None

            dup, label = self._find_exact_duplicate(new)
            if dup:
                self.audit.log(event="new_phone_exists",
                               detail=f"new={mask_phone(new)} 占用方{label} {dup.user_no or dup.job_number}", **base)
                return (Outcome(DENIED, f"手机号 {new} 已被占用，无法修改。"),
                        duplicate_card(new, dup.phone or dup.phone_masked, (dup.job_number or dup.user_no) if label == "工号" else dup.user_no,
                                       dup.name or dup.name_masked, label), None)

            if self.dry_run:
                self.audit.log(event="dry_run", detail=f"new={mask_phone(new)}", **base)
                return Outcome(DRY, f"[试运行] 将把员工ID {staff.user_no} 的手机号由 {old} 改为 {new}，"
                                    "未发送验证码，未写入 DMS。"), None, None
            name = detail.get("userName") or staff.name or staff.name_masked or ""
            self.audit.log(event="prepared", detail=f"new={mask_phone(new)}", **base)
            return Outcome(CONFIRM, ""), None, Plan(staff.user_id_str, staff.user_no, name, old, new)
        except Exception as e:  # noqa: BLE001
            return self._error(e, base), None, None

    def send_code(self, plan: Plan, ctx: Ctx) -> Outcome:
        """After the requester confirmed: re-check against the record as it is now, text the code to the NEW number and
        wait for 「验证码 1234」."""
        base = self._base(ctx, phone=plan.old_phone, target_user_no=plan.user_no)
        try:
            detail = self.dms.get_detail(plan.user_id_str)
            if not same_phone(detail.get("phoneNumber", ""), plan.old_phone) or str(detail.get("status", "")) != ACTIVE:
                self.audit.log(event="stale_pending", detail="changed before the code was sent", **base)
                return Outcome(INVALID, f"员工ID {plan.user_no} 的资料在你发起之后被改动过，为避免出错，没有发送验证码。"
                                        "请重新发起「改手机号」。")
            dup, _label = self._find_exact_duplicate(plan.new_phone)
            if dup:
                self.audit.log(event="new_phone_exists", detail=f"new={mask_phone(plan.new_phone)} (at send time)", **base)
                return Outcome(DENIED, f"手机号 {plan.new_phone} 已被占用，无法修改，没有发送验证码。")
            area_code = detail.get("areaCode") or "+1"
            self.dms.send_sms_captcha(area_code, plan.new_phone)
            with self._lock:
                self._pending[(ctx.chat_id, ctx.requester)] = _Pending(
                    expires_at=self._now() + PENDING_TTL_S, user_id_str=plan.user_id_str,
                    user_no=plan.user_no, old_phone=plan.old_phone, new_phone=plan.new_phone, detail=detail)
            self.audit.log(event="sms_sent", detail=f"new={mask_phone(plan.new_phone)}", **base)
            return Outcome(DONE, f"验证码已发送到新手机号 {mask_phone(plan.new_phone)}，请向司机确认验证码后，"
                                 f"回复「验证码 1234」（换成实际验证码）完成修改，{PENDING_TTL_S // 60} 分钟内有效。")
        except Exception as e:  # noqa: BLE001
            return self._error(e, base)

    def _find_exact_duplicate(self, new_phone: str):
        """(holder, 员工ID/工号 label) or (None, ""). Search is fuzzy, so confirm any hit's FULL phone (from its own detail)
        really matches before treating it as a real conflict. The number may belong to an external driver OR an internal employee."""
        for search, label in ((self.dms.search_external_by_phone, "员工ID"), (self.dms.search_internal_by_phone, "工号")):
            for d in search(new_phone):
                try:
                    detail = self.dms.get_detail(d.user_id_str)
                except Exception:  # noqa: BLE001
                    continue
                if same_phone(detail.get("phoneNumber", ""), new_phone):
                    return replace(d, name=detail.get("userName") or "", phone=detail.get("phoneNumber") or ""), label
        return None, ""

    # ------------------------------------------------------------------ step 2
    def confirm(self, code: str, ctx: Ctx) -> Outcome:
        if not code:
            return Outcome(INVALID, "没有识别到验证码，请回复「验证码 1234」（换成实际验证码）。")
        key = (ctx.chat_id, ctx.requester)
        with self._lock:
            pending = self._pending.get(key)
            if pending and pending.expires_at < self._now():
                del self._pending[key]
                pending = None
        if not pending:
            return Outcome(INVALID, "没有待确认的改手机号请求（或验证码已过期），请重新发起修改。")
        base = self._base(ctx, phone=pending.old_phone, target_user_no=pending.user_no)
        try:
            # one write per employee at a time, and the write is built from the record as it is NOW: the one stored when
            # the SMS was sent can be minutes old (a 换车队 / 离职 in between would be silently undone by it)
            with self.dms._user_lock(str(pending.user_id_str)):
                fresh = self.dms.get_detail(pending.user_id_str)
                if not same_phone(fresh.get("phoneNumber", ""), pending.old_phone):
                    with self._lock:
                        self._pending.pop(key, None)
                    reason = "确认时员工详情里的手机号已不是原来的号码"
                    self.audit.log(event="stale_pending", detail=reason, **base)
                    return Outcome(INVALID, f"员工ID {pending.user_no} 的资料在你发起之后被改动过（手机号已变），"
                                            "为避免覆盖，没有修改。请重新发起「改手机号」。")
                if str(fresh.get("status", "")) != ACTIVE:
                    with self._lock:
                        self._pending.pop(key, None)
                    self.audit.log(event="stale_pending", detail="no longer active", **base)
                    return Outcome(DENIED, f"员工ID {pending.user_no} 现在不是在职状态，没有修改手机号。")
                self.audit.log(event="attempt", detail=f"new={mask_phone(pending.new_phone)}", **base)
                self.dms.update_external_phone(fresh, pending.new_phone, code)
            after = self.dms.get_detail(pending.user_id_str).get("phoneNumber", "")
            if not same_phone(after, pending.new_phone):
                reason = f"保存后手机号仍为 {after!r}，与预期 {pending.new_phone} 不符"
                self.audit.log(event="verify_failed", detail=reason, **base)
                return Outcome(ESCALATE, f"员工ID {pending.user_no} 修改未生效，已转人工处理。", reason)
            with self._lock:
                self._pending.pop(key, None)
            self.audit.log(event="ok", **base)
            return Outcome(DONE, f"员工ID {pending.user_no} 的手机号已由 {pending.old_phone} 改为 {pending.new_phone}。")
        except DmsError as e:
            if isinstance(e, (DmsAuthError, DmsRateLimited)):
                return self._error(e, base)
            # DMS doesn't document a distinct code for "wrong/expired captcha" (not seen in the HAR), so
            # this also fires for an actual wrong code the requester typed; the pending request is left
            # in place (not popped) so a retry within the TTL window is still possible without redoing
            # step 1.
            log.exception("DMS error")
            self.audit.log(event="dms_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败（也可能是验证码错了或过期），可核对后重新回复「验证码 ...」，已同时转人工处理。", str(e))
        except Exception as e:  # noqa: BLE001
            return self._error(e, base)

    def _error(self, e: Exception, base: dict) -> Outcome:
        if isinstance(e, DmsRateLimited):
            self.audit.log(event="dms_rate_limited", **base)
            return Outcome(DENIED, "DMS 提示请求过于频繁，请稍后再试。")
        if isinstance(e, DmsAuthError):
            self.audit.log(event="auth_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 登录已失效，已通知管理员，请稍后再试。", f"DMS token 失效/无权限：{e}\n{TOKEN_HELP}")
        if isinstance(e, DmsError):
            log.exception("DMS error")
            self.audit.log(event="dms_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e))
        log.exception("unhandled error")
        try:
            self.audit.log(event="error", detail=repr(e), **base)
        except Exception:  # noqa: BLE001
            log.exception("audit also failed")
        return Outcome(ESCALATE, "机器人内部错误，已转人工处理。", repr(e))
