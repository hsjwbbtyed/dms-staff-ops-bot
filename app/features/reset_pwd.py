"""Feature: reset an employee's DMS password.

Two cases, same command `重置 <手机号>`:
  external staff -> password mailed to the REQUESTER: requester's Lark employee_no is looked up
                    among DMS internal staff, and that email goes into DMS's email box.
                    (External staff are not in the Lark group; an internal colleague asks for them.)
  internal staff -> resetPwd only; DMS mails the new password to the email it already stores.
The email is never taken from message text. Two steps: prepare() -> confirm card -> execute().
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, replace
from typing import Callable

from ..core.audit import Audit
from ..core.card import with_cancel
from ..core.dms import (ACTIVE, STATUS_NAME, EXTERNAL, INTERNAL, DmsAuthError, DmsClient, DmsError,
                        DmsNotSupported, DmsRateLimited, Staff, same_phone)
from ..core.outcome import CHOOSE, CONFIRM, DENIED, DONE, DRY, ESCALATE, INVALID, NOTFOUND, TOKEN_HELP, Ctx, Outcome
from ..core.security import email_allowed, validate_phone

log = logging.getLogger(__name__)
FEATURE = "reset_pwd"
KIND_NAME = {EXTERNAL: "外部员工", INTERNAL: "内部员工"}
ID_NAME = {EXTERNAL: "员工ID", INTERNAL: "工号"}          # what DMS calls the number of each kind


DEFAULT_TARGET_EMAIL_DOMAINS = ["gmail.com", "outlook.com"]
RESET_NEED_EMAIL = "重置密码必须在指令里写收新密码的邮箱，例如：重置 <手机号> <邮箱>（顺序不限）。"


class ResetService:
    def __init__(self, dms: DmsClient, audit: Audit, *, dry_run: bool, internal_enabled: bool,
                 email_domains: list[str], employee_no_of: Callable[[str], str | None],
                 profile_email_of: Callable[[str], str | None] | None = None,
                 email_map: dict[str, str] | None = None,
                 target_email_domains: list[str] | None = None):
        self.dms, self.audit, self.dry_run = dms, audit, dry_run
        # Mailboxes TYPED in the command (external staff have no company mailbox) may also use these public domains.
        self.target_email_domains = DEFAULT_TARGET_EMAIL_DOMAINS if target_email_domains is None else target_email_domains
        self.internal_enabled, self.email_domains = internal_enabled, email_domains
        self.employee_no_of = employee_no_of      # Lark open_id -> employee_no
        self.email_map = email_map or {}
        self.profile_email_of = profile_email_of  # Lark open_id -> mailbox in the requester's own profile

    def _base(self, ctx: Ctx, **kw) -> dict:
        return dict(feature=FEATURE, requester=ctx.requester, chat_id=ctx.chat_id,
                    message_id=ctx.message_id, dry_run=self.dry_run, **kw)

    # ------------------------------------------------------------------ step 1
    def prepare(self, raw_phone: str, hint: str | None, ctx: Ctx) -> tuple[Outcome, Staff | None]:
        """Find exactly one active target. Returns (CONFIRM, staff) or (final outcome, None)."""
        phone, err = validate_phone(raw_phone)
        if not phone:
            self.audit.log(event="invalid_phone", phone=raw_phone, detail=err, **self._base(ctx))
            return Outcome(INVALID, err), None
        base = self._base(ctx, phone=phone)
        if hint == INTERNAL and not self.internal_enabled:
            self.audit.log(event="internal_disabled", **base)
            return Outcome(DENIED, "内部员工密码重置暂未开通。"), None
        try:
            found: list[Staff] = []
            if hint != INTERNAL:
                found += self.dms.search_external_by_phone(phone)
            if hint != EXTERNAL and self.internal_enabled:
                found += self.dms.search_internal_by_phone(phone)
            if not found:
                self.audit.log(event="not_found", **base)
                return Outcome(NOTFOUND, f"{phone} 不存在，请核对手机号后重发。"), None
            if len(found) > 1:
                active = [c for c in found if c.status == ACTIVE]
                if len(active) == 1:                      # the others are 离职: obviously not the one to reset
                    skipped = ", ".join(f"{c.kind}:{c.user_no}" for c in found if c is not active[0])
                    self.audit.log(event="skip_inactive", detail=f"skipped non-active: {skipped}"[:200], **base)
                    found = active
                else:
                    return self._several(found, active, phone, base)
            staff = found[0]
            if staff.status != ACTIVE:
                self.audit.log(event="not_active", target_kind=staff.kind,
                               target_user_no=staff.user_no, **base)
                return Outcome(DENIED, f"工号 {staff.user_no} 当前不是在职状态，不能重置密码。"), None
            # The search may be fuzzy: confirm the unmasked phone on the record really matches.
            detail = self.dms.get_detail(staff.user_id_str)
            if not same_phone(detail.get("phoneNumber", ""), phone):
                reason = "详情中的手机号与查询手机号不一致"
                self.audit.log(event="escalate", target_kind=staff.kind, target_user_no=staff.user_no,
                               detail=reason, **base)
                return Outcome(ESCALATE, f"{reason}，已转人工处理。", reason), None
            self.audit.log(event="search", target_kind=staff.kind, target_user_no=staff.user_no, **base)
            staff = replace(staff, name=detail.get("userName") or "", phone=detail.get("phoneNumber") or phone)
            return Outcome(CONFIRM, ""), staff
        except Exception as e:  # noqa: BLE001
            return self._error(e, base), None

    def _described(self, found: list[Staff]) -> list["Cand"]:
        """Real name, number, phone and mailbox from each record's detail (nothing masked)."""
        out = []
        for c in found:
            d = self.dms.get_detail(c.user_id_str)
            out.append(Cand(replace(c, name=d.get("userName") or "", phone=d.get("phoneNumber") or ""),
                            str(d.get("email") or "")))
        return out

    def _several(self, found: list[Staff], active: list[Staff], phone: str, base: dict):
        """One number, several accounts and not exactly one of them in service: show everything in plain text and, when
        two or more can be reset, let the requester pick which (nothing is guessed)."""
        everyone = self._described(found)
        mine = [c for c in everyone if c.staff.status == ACTIVE and same_phone(c.staff.phone, phone)]
        if len(mine) == 1:                                # the other active ones carry a different real phone: fuzzy hits
            self.audit.log(event="search", target_kind=mine[0].staff.kind, target_user_no=mine[0].staff.user_no, **base)
            return Outcome(CONFIRM, ""), mine[0].staff
        listing = "\n".join(c.line() for c in everyone)
        if not mine:
            self.audit.log(event="not_active", detail=f"{len(found)} matches, none usable", **base)
            return Outcome(DENIED, f"{phone} 匹配到 {len(found)} 个账号，没有可重置的在职账号：\n{listing}"), None
        self.audit.log(event="choose", detail=f"{len(mine)} active candidates", **base)
        left = [c for c in everyone if c not in mine]
        note = ("\n".join(["已跳过（不可重置）："] + [c.line() for c in left])) if left else ""
        return Outcome(CHOOSE, note), mine

    def prepare_job(self, job: str, ctx: Ctx) -> tuple[Outcome, Staff | None]:
        """`重置 <工号>`: find the INTERNAL employee by 员工工号 (exact) and ask for confirmation. Same checks as by phone."""
        base = self._base(ctx)
        if not self.internal_enabled:
            self.audit.log(event="internal_disabled", **base)
            return Outcome(DENIED, "内部员工密码重置暂未开通。"), None
        try:
            found = self.dms.search_internal_by_job_number(job)
            if not found:
                self.audit.log(event="not_found", detail=f"job {job}", **base)
                return Outcome(NOTFOUND, f"内部员工里没有工号 {job}，请核对后重发。"), None
            if len(found) > 1:
                reason = f"工号 {job} 匹配到 {len(found)} 个账号"
                self.audit.log(event="escalate", detail=reason, **base)
                return Outcome(ESCALATE, f"{reason}，已转人工处理。", reason), None
            staff = found[0]
            if staff.status != ACTIVE:
                self.audit.log(event="not_active", target_kind=staff.kind, target_user_no=staff.user_no, **base)
                return Outcome(DENIED, f"工号 {job} 当前不是在职状态，不能重置密码。"), None
            detail = self.dms.get_detail(staff.user_id_str)
            self.audit.log(event="search", target_kind=staff.kind, target_user_no=staff.user_no, detail=f"job {job}", **base)
            return Outcome(CONFIRM, ""), replace(staff, name=detail.get("userName") or "",
                                                 phone=detail.get("phoneNumber") or "")
        except Exception as e:  # noqa: BLE001
            return self._error(e, base), None

    def check_target_email(self, email: str, phone: str, ctx: Ctx) -> Outcome | None:
        """Mailbox typed in the command: must be inside the allowed domains. None = fine."""
        allowed = list(self.email_domains) + [d for d in self.target_email_domains if d not in self.email_domains]
        if email_allowed(allowed if self.email_domains else [], email):
            return None
        self.audit.log(event="email_domain_denied", email=email, **self._base(ctx, phone=phone))
        return Outcome(DENIED, f"邮箱域名不在允许范围内（允许：{', '.join(allowed) or '无'}）。")

    # ------------------------------------------------------------------ step 2
    def execute(self, kind: str, user_id_str: str, user_no: str, phone: str, ctx: Ctx,
                email_override: str = "", dry: bool = False) -> Outcome:
        """Run after the requester clicked confirm. email_override = mailbox typed in the command.
        dry = the command carried `dry` / `试运行`: preview only, even when RESET_DRY_RUN is off."""
        dry_run = self.dry_run or dry
        base = self._base(ctx, phone=phone, target_kind=kind, target_user_no=user_no)
        base["dry_run"] = dry_run
        email = ""
        try:
            if kind == EXTERNAL:
                if email_override:
                    email = email_override.strip().lower()
                    denied = self.check_target_email(email, phone, ctx)   # re-checked at execution time
                    if denied:
                        return denied
                else:        # a card from before this rule, or a hand-made click: no mailbox typed = no reset
                    self.audit.log(event="email_missing", **base)
                    return Outcome(DENIED, RESET_NEED_EMAIL)
                base["email"] = email
                if dry_run:
                    self.audit.log(event="dry_run", **base)
                    return Outcome(DRY, f"[试运行] 将重置工号 {user_no} 的密码，并发送到 {email}，未写入 DMS。")
                self.audit.log(event="attempt", **base)
                self.dms.reset_external_and_send(user_id_str, email)
                self.audit.log(event="ok", **base)
                return Outcome(DONE, f"工号 {user_no} 的密码已重置，新密码已发送到 {email}。")
            # internal
            if dry_run:
                self.audit.log(event="dry_run", **base)
                return Outcome(DRY, f"[试运行] 将重置内部员工 {user_no} 的密码，由 DMS 发送到其系统已存邮箱，未写入 DMS。")
            self.audit.log(event="attempt", **base)
            self.dms.reset_internal(user_id_str)
            self.audit.log(event="ok", **base)
            return Outcome(DONE, f"内部员工 {user_no} 的密码已重置，新密码已发送到其系统已存的邮箱。")
        except Exception as e:  # noqa: BLE001
            return self._error(e, base)

    def _requester_email(self, ctx: Ctx) -> tuple[str, str]:
        """Requester's Lark employee_no -> DMS internal staff -> email. Returns (email, problem)."""
        if self.email_map:              # admin-maintained allowlist: the only source when configured
            email = self.email_map.get(ctx.requester.lower(), "")
            if not email:
                return "", "提问人不在 RESET_EMAIL_MAP 登记名单里"
            if not email_allowed(self.email_domains, email):
                return "", "登记的邮箱域名不在允许范围内"
            return email, ""
        if self.profile_email_of:       # preferred: the requester's own Lark profile mailbox
            email = self.profile_email_of(ctx.requester)
            if email:
                if not email_allowed(self.email_domains, email):
                    return "", "飞书资料里的邮箱域名不在允许范围内"
                return email, ""
        employee_no = self.employee_no_of(ctx.requester)
        if not employee_no:
            return "", "读取不到提问人的飞书工号（检查通讯录权限 / 该用户是否有工号）"
        email = self.dms.find_internal_email_by_employee_no(employee_no)
        if not email:
            return "", f"DMS 内部员工里查不到工号 {employee_no} 或其邮箱为空"
        if not email_allowed(self.email_domains, email):
            return "", f"工号 {employee_no} 的邮箱域名不在允许范围内"
        return email, ""

    def _error(self, e: Exception, base: dict) -> Outcome:
        if isinstance(e, DmsRateLimited):
            self.audit.log(event="dms_rate_limited", **base)
            return Outcome(DENIED, "DMS 提示请求过于频繁，请稍后再试。")
        if isinstance(e, DmsAuthError):
            self.audit.log(event="auth_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 登录已失效，已通知管理员，请稍后再试。", f"DMS token 失效/无权限：{e}\n{TOKEN_HELP}")
        if isinstance(e, DmsNotSupported):
            self.audit.log(event="not_supported", detail=str(e), **base)
            return Outcome(ESCALATE, "该操作所需的 DMS 接口尚未接入，已转人工处理。", str(e))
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


@dataclass(frozen=True)
class Cand:
    """A reset candidate with its real (unmasked) details."""
    staff: Staff
    email: str = ""

    def line(self) -> str:
        s = self.staff
        mail = f"，邮箱 {self.email}" if self.email else ""
        return (f"· {KIND_NAME[s.kind]} {s.name or s.name_masked}，{ID_NAME[s.kind]} {s.job_number or s.user_no}，手机 {s.phone}，"
                f"{STATUS_NAME.get(s.status, s.status)}，{s.group_names} {s.post_name}{mail}")


def choice_card(cands: list[Cand], ctx: Ctx, phone: str, email: str, dry: bool, nonce: str, note: str = "") -> dict:
    """One block per account, real names and numbers, and one button each. The buttons share a nonce: one click only."""
    now = int(time.time())
    blocks, buttons = [], []
    for c in cands:
        s = c.staff
        blocks.append(f"**{KIND_NAME[s.kind]}**　{s.name or s.name_masked}\n{ID_NAME[s.kind]} {s.job_number or s.user_no}　手机 {s.phone}"
                      f"　{STATUS_NAME.get(s.status, s.status)}\n{s.group_names} {s.post_name}"
                      + (f"\n邮箱 {c.email}（新密码由 DMS 发到这里）" if s.kind == INTERNAL and c.email else ""))
        buttons.append({"tag": "button", "type": "danger",
                        "text": {"tag": "plain_text", "content": f"重置这个：{KIND_NAME[s.kind]} {s.job_number or s.user_no}"},
                        "value": {"act": "reset", "kind": s.kind, "uid": s.user_id_str, "no": s.user_no,
                                  "requester": ctx.requester, "phone": phone, "dry": dry, "nonce": nonce, "ts": now,
                                  "email": email if s.kind == EXTERNAL else ""}})
    tail = ("**【试运行】点按钮只预览，不会真的重置。**\n" if dry else "") + \
           "这个手机号对应多个在职账号，请选要重置的那一个（点一次即执行）。"
    if email:
        tail += f"外部员工的新密码会发到你指定的 **{email}**。"
    body = "\n\n".join(blocks) + (f"\n\n{note}" if note else "") + f"\n\n{tail}"
    card = {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "重置密码：选择账号"}, "template": "orange"},
            "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": body}},
                         {"tag": "action", "actions": buttons}]}
    return with_cancel(card, ctx.requester, "reset", nonce)


def _confirm_card(staff: Staff, ctx: Ctx, phone: str, email: str = "", dry: bool = False) -> dict:
    """Lark interactive card: masked info + a confirm button only the requester may press."""
    if staff.kind == EXTERNAL and email:
        tail = f"确认后将重置该员工密码，并把新密码发送到你在指令里指定的邮箱：**{email}**。请核对无误再点确认。"
    elif staff.kind == EXTERNAL:
        tail = "确认后将重置该员工密码，并把新密码发送到**你本人**的企业邮箱（按你的工号在 DMS 内部员工中查得）。"
    else:
        tail = "确认后将重置该员工密码，新密码由 DMS 发送到其**系统中已存的邮箱**。"
    if dry:
        tail = "**【试运行】点确认只预览，不会真的重置，也不会发邮件。**\n" + tail
    body = (f"**类型**：{KIND_NAME[staff.kind]}\n**姓名**：{staff.name or staff.name_masked}\n**{ID_NAME[staff.kind]}**：{staff.user_no}\n"
            f"**手机**：{staff.phone or staff.phone_masked}\n**站点/分组**：{staff.group_names}\n**岗位**：{staff.post_name}\n\n{tail}")
    return {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "重置密码"}, "template": "orange"},
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": body}},
                {"tag": "action", "actions": [{
                    "tag": "button", "type": "danger",
                    "text": {"tag": "plain_text", "content": "确认重置"},
                    "value": {"act": "reset", "kind": staff.kind, "uid": staff.user_id_str,
                              "no": staff.user_no, "requester": ctx.requester, "phone": phone,
                              "email": email if staff.kind == EXTERNAL else "", "dry": dry}}]}]}


def confirm_card(staff: Staff, ctx: Ctx, phone: str, email: str = "", dry: bool = False) -> dict:
    return with_cancel(_confirm_card(staff, ctx, phone, email, dry), ctx.requester, "reset", staff.user_id_str)
