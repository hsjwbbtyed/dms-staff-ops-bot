"""Feature: change an employee's on-job status (在职 / 离职). The requester does not say whether the
person is internal or external, so BOTH the 内部员工 and 外部员工 tabs are searched by phone.

Outcomes: DONE (changed + verified) | NOOP (already there) | DRY (preview) |
INVALID / NOTFOUND (requester re-checks) | ESCALATE (anomaly -> owner).
"""
from __future__ import annotations

import logging

from ..core.audit import Audit
from ..core.dms import (EXTERNAL, STATUS_NAME, DmsAuthError, DmsClient, DmsError, DmsRateLimited,
                        same_phone)
from ..core.outcome import DENIED, DONE, DRY, ESCALATE, INVALID, NOOP, NOTFOUND, TOKEN_HELP, Ctx, Outcome
from ..core.security import validate_phone

log = logging.getLogger(__name__)
FEATURE = "status"


class StatusService:
    def __init__(self, dms: DmsClient, audit: Audit, global_dry_run: bool):
        self.dms, self.audit, self.global_dry_run = dms, audit, global_dry_run

    def run(self, raw_phone: str, status: str, force_dry: bool, ctx: Ctx) -> Outcome:
        dry = force_dry or self.global_dry_run
        base = dict(feature=FEATURE, requester=ctx.requester, chat_id=ctx.chat_id,
                    message_id=ctx.message_id, to_status=status, dry_run=dry)
        phone, err = validate_phone(raw_phone)
        if not phone:
            self.audit.log(event="invalid_phone", phone=raw_phone, detail=err, **base)
            return Outcome(INVALID, err)
        base["phone"] = phone
        target, user_no = STATUS_NAME[status], ""
        try:
            found = self.dms.search_external_by_phone(phone) + self.dms.search_internal_by_phone(phone)
            if not found:
                self.audit.log(event="not_found", **base)
                return Outcome(NOTFOUND, f"{phone} 在内部、外部员工里都不存在，请核对手机号后重发。")
            if len(found) > 1:
                reason = f"匹配到 {len(found)} 个员工（内部/外部）"
                self.audit.log(event="escalate", detail=reason, **base)
                return Outcome(ESCALATE, f"{reason}，已转人工处理。", reason)
            staff = found[0]
            user_no = staff.user_no
            kind = "外部员工" if staff.kind == EXTERNAL else "内部员工"
            base["target_kind"] = staff.kind
            who = f"{kind}工号 {user_no}（{staff.name_masked} · {staff.post_name} · {staff.group_names}）"

            detail = self.dms.get_detail(staff.user_id_str)
            if not same_phone(detail.get("phoneNumber", ""), phone):
                reason = "详情中的手机号与查询手机号不一致"
                self.audit.log(event="escalate", target_user_no=user_no, detail=reason, **base)
                return Outcome(ESCALATE, f"{reason}，已转人工处理。", reason)

            current = str(detail.get("status", ""))
            base["from_status"] = current
            if current == status:
                self.audit.log(event="noop", target_user_no=user_no, **base)
                return Outcome(NOOP, f"{who} 已经是「{target}」，无需修改。")
            frm = STATUS_NAME.get(current, current)
            can_write = staff.kind == EXTERNAL or self.dms.INTERNAL_UPDATE_SUPPORTED
            if dry:
                self.audit.log(event="dry_run", target_user_no=user_no, **base)
                note = "" if can_write else "（注意：内部员工的修改接口尚未接入，正式运行时会转人工）"
                return Outcome(DRY, f"[试运行] {who} 将由「{frm}」改为「{target}」，未写入 DMS。{note}")
            if not can_write:
                reason = "内部员工的修改在职状态接口尚未接入"
                self.audit.log(event="not_supported", target_user_no=user_no, detail=reason, **base)
                return Outcome(ESCALATE, f"{who} 是内部员工，机器人暂不能修改，已转人工处理。", reason)

            # Log BEFORE writing: if the audit store is broken we refuse to change DMS.
            self.audit.log(event="attempt", target_user_no=user_no, **base)
            (self.dms.update_external if staff.kind == EXTERNAL else self.dms.update_internal)(detail, status)
            after = str(self.dms.get_detail(staff.user_id_str).get("status", ""))
            if after != status:
                reason = f"保存后状态仍为 {after}，与预期 {status} 不符"
                self.audit.log(event="verify_failed", target_user_no=user_no, detail=reason, **base)
                return Outcome(ESCALATE, f"工号 {user_no} 修改未生效，已转人工处理。", reason)
            self.audit.log(event="ok", target_user_no=user_no, **base)
            return Outcome(DONE, f"{who} 已由「{frm}」改为「{target}」。")
        except DmsRateLimited:
            self.audit.log(event="dms_rate_limited", target_user_no=user_no, **base)
            return Outcome(DENIED, "DMS 提示请求过于频繁，请稍后再试。")
        except DmsAuthError as e:
            self.audit.log(event="auth_error", target_user_no=user_no, detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 登录已失效，已通知管理员，请稍后再试。", f"DMS token 失效/无权限：{e}\n{TOKEN_HELP}")
        except DmsError as e:
            log.exception("DMS error")
            self.audit.log(event="dms_error", target_user_no=user_no, detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e))
        except Exception as e:  # noqa: BLE001 - last resort, must reach the owner
            log.exception("unhandled error")
            try:
                self.audit.log(event="error", target_user_no=user_no, detail=repr(e), **base)
            except Exception:  # noqa: BLE001
                log.exception("audit also failed")
            return Outcome(ESCALATE, "机器人内部错误，已转人工处理。", repr(e))
