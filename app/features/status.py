"""Feature: change an EXTERNAL employee's on-job status (在职 / 离职). Internal staff are out of scope.

  改在职 <手机号>  -> applied immediately.
  改离职 <手机号>  -> a confirmation card (name + phone echoed) first; applied only when the requester clicks it.

Outcomes: DONE | NOOP (already there) | DRY (preview) | CONFIRM (card needed) |
INVALID / NOTFOUND / DENIED (requester can fix) | ESCALATE (anomaly -> owner).
"""
from __future__ import annotations

import logging
import time

from ..core.audit import Audit
from ..core.dms import (LEFT, STATUS_NAME, DmsAuthError, DmsClient, DmsError, DmsRateLimited,
                        same_phone)
from ..core.outcome import (CONFIRM, DENIED, DONE, DRY, ESCALATE, INVALID, NOOP, NOTFOUND, TOKEN_HELP, Ctx,
                            Outcome)
from ..core.security import fmt_phone, validate_phone

log = logging.getLogger(__name__)
FEATURE = "status"
CONFIRM_TTL_S = 30 * 60        # a confirmation card stops working after 30 minutes


class StatusService:
    def __init__(self, dms: DmsClient, audit: Audit, global_dry_run: bool):
        self.dms, self.audit, self.global_dry_run = dms, audit, global_dry_run

    # ------------------------------------------------------------------ helpers
    def _base(self, ctx: Ctx, status: str, dry: bool, phone: str = "") -> dict:
        return dict(feature=FEATURE, requester=ctx.requester, chat_id=ctx.chat_id, message_id=ctx.message_id,
                    to_status=status, dry_run=dry, phone=phone)

    @staticmethod
    def _who(detail: dict, post: str = "", groups: str = "") -> str:
        extra = " · ".join(x for x in (post, groups) if x)
        return (f"工号 {detail.get('userNo', '')}（{detail.get('userName', '')} · "
                f"{fmt_phone(detail.get('phoneNumber', ''))}{' · ' + extra if extra else ''}）")

    def _peek_status(self, uid: str) -> str | None:
        """Current status as DMS reports it, or None if it cannot be read."""
        try:
            return str(self.dms.get_detail(uid).get("status", ""))
        except Exception:  # noqa: BLE001
            log.exception("could not re-read status")
            return None

    # ------------------------------------------------------------------ step 1: from the chat message
    def run(self, raw_phone: str, status: str, force_dry: bool, ctx: Ctx) -> Outcome:
        dry = force_dry or self.global_dry_run
        base = self._base(ctx, status, dry)
        phone, err = validate_phone(raw_phone)
        if not phone:
            self.audit.log(event="invalid_phone", detail=err, **{**base, "phone": raw_phone})
            return Outcome(INVALID, err)
        base["phone"] = phone
        user_no = ""
        try:
            found = self.dms.search_external_by_phone(phone)
            if not found:
                self.audit.log(event="not_found", **base)
                return Outcome(NOTFOUND, f"{phone} 在外部员工里不存在（本功能只处理外部员工），请核对手机号后重发。")
            if len(found) > 1:                      # phone <-> account is 1:1, so this is a data problem
                reason = f"匹配到 {len(found)} 个员工"
                self.audit.log(event="escalate", detail=reason, **base)
                return Outcome(ESCALATE, f"{reason}，已转人工处理。", reason)
            staff = found[0]
            user_no = staff.user_no
            detail = self.dms.get_detail(staff.user_id_str)
            if not same_phone(detail.get("phoneNumber", ""), phone):
                reason = "详情中的手机号与查询手机号不一致"
                self.audit.log(event="escalate", target_user_no=user_no, detail=reason, **base)
                return Outcome(ESCALATE, f"{reason}，已转人工处理。", reason)

            who = self._who(detail, staff.post_name, staff.group_names)
            current = str(detail.get("status", ""))
            base["from_status"] = current
            target, frm = STATUS_NAME[status], STATUS_NAME.get(current, current)
            if current == status:
                self.audit.log(event="noop", target_user_no=user_no, **base)
                return Outcome(NOOP, f"{who} 已经是「{target}」，无需修改。")
            if dry:
                self.audit.log(event="dry_run", target_user_no=user_no, **base)
                return Outcome(DRY, f"[试运行] {who} 将由「{frm}」改为「{target}」，未写入 DMS。")
            if status == LEFT:                      # 离职 needs a second confirmation
                self.audit.log(event="confirm_requested", target_user_no=user_no, **base)
                return Outcome(CONFIRM, "", data=dict(
                    uid=staff.user_id_str, no=user_no, phone=phone, name=detail.get("userName", ""),
                    post=staff.post_name, groups=staff.group_names, frm=frm, to=status, src=ctx.message_id))
            return self._write(staff.user_id_str, detail, status, who, base, user_no)
        except Exception as e:  # noqa: BLE001
            return self._error(e, base, user_no)

    # ------------------------------------------------------------------ step 2: after the card was clicked
    def confirm(self, uid: str, phone: str, status: str, ctx: Ctx, issued_at: float | None = None) -> Outcome:
        """Everything is re-read and re-checked: the card may be minutes old."""
        dry = self.global_dry_run
        base = self._base(ctx, status, dry, phone)
        user_no = ""
        try:
            if issued_at is not None and time.time() - issued_at > CONFIRM_TTL_S:
                self.audit.log(event="confirm_expired", **base)
                return Outcome(DENIED, "确认卡片已过期（超过 30 分钟），请重新发送指令。")
            detail = self.dms.get_detail(uid)
            user_no = str(detail.get("userNo", ""))
            if not same_phone(detail.get("phoneNumber", ""), phone):
                reason = "确认时详情中的手机号与卡片不一致"
                self.audit.log(event="escalate", target_user_no=user_no, detail=reason, **base)
                return Outcome(ESCALATE, f"{reason}，已转人工处理。", reason)
            who = self._who(detail)
            current = str(detail.get("status", ""))
            base["from_status"] = current
            if current == status:
                self.audit.log(event="noop", target_user_no=user_no, **base)
                return Outcome(NOOP, f"{who} 已经是「{STATUS_NAME[status]}」，无需修改。")
            if dry:
                self.audit.log(event="dry_run", target_user_no=user_no, **base)
                return Outcome(DRY, f"[试运行] {who} 将改为「{STATUS_NAME[status]}」，未写入 DMS。")
            return self._write(uid, detail, status, who, base, user_no)
        except Exception as e:  # noqa: BLE001
            return self._error(e, base, user_no)

    # ------------------------------------------------------------------ the write
    def _write(self, uid: str, detail: dict, status: str, who: str, base: dict, user_no: str) -> Outcome:
        target = STATUS_NAME[status]
        frm = STATUS_NAME.get(base.get("from_status", ""), base.get("from_status", ""))
        phone = base["phone"]
        # Log BEFORE writing: if the audit store is broken we refuse to change DMS.
        self.audit.log(event="attempt", target_user_no=user_no, **base)
        landed = False
        try:
            self.dms.update_external(detail, status)
        except (DmsRateLimited, DmsAuthError):
            raise                                   # rejected before execution: nothing changed
        except Exception as e:  # noqa: BLE001      # outcome unknown (timeout, 5xx...): look at the real state
            actual = self._peek_status(uid)
            shown = STATUS_NAME.get(actual, actual) if actual is not None else "读取失败"
            self.audit.log(event="write_error", target_user_no=user_no, detail=f"{e!r}; 当前状态={shown}", **base)
            if actual != status:
                return Outcome(ESCALATE, f"工号 {user_no} 保存出错，已转人工处理。",
                               f"保存请求出错：{e}\nDMS 当前状态：{shown}（期望 {target}）")
            landed = True                           # the request errored on our side but DMS did apply it
        after = status if landed else self._peek_status(uid)
        if after != status:
            shown = STATUS_NAME.get(after, after) if after is not None else "读取失败"
            reason = f"保存后状态为 {shown}，与预期 {target} 不符"
            self.audit.log(event="verify_failed", target_user_no=user_no, detail=reason, **base)
            return Outcome(ESCALATE, f"工号 {user_no} 修改未生效或无法确认，已转人工处理。", reason)
        self.audit.log(event="ok", target_user_no=user_no, **base)
        undo = STATUS_NAME.get(base.get("from_status", ""), "")
        hint = f"\n如需撤销，回复：@我 改{undo} {phone}" if undo else ""
        return Outcome(DONE, f"{who} 已由「{frm}」改为「{target}」。{hint}")

    # ------------------------------------------------------------------ errors
    def _error(self, e: Exception, base: dict, user_no: str) -> Outcome:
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


def confirm_card(d: dict, requester: str, chat_id: str) -> dict:
    """Confirmation card for 改离职: echoes who is about to be changed. Only the requester may press it."""
    body = (f"**姓名**：{d['name']}\n**手机**：{fmt_phone(d['phone'])}\n**工号**：{d['no']}\n"
            f"**站点/分组**：{d['groups']}\n**岗位**：{d['post']}\n**当前状态**：{d['frm']}\n\n"
            f"确认后将把该员工改为 **离职**。核对无误请点按钮；不需要请忽略此卡片（30 分钟后自动失效）。")
    return {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "确认改为离职"}, "template": "red"},
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": body}},
                {"tag": "action", "actions": [{
                    "tag": "button", "type": "danger",
                    "text": {"tag": "plain_text", "content": "确认改为离职"},
                    "value": {"act": "status", "uid": d["uid"], "phone": d["phone"], "to": d["to"],
                              "no": d["no"], "requester": requester, "chat": chat_id, "src": d["src"],
                              "ts": int(time.time())}}]}]}
