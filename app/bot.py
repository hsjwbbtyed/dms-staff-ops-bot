"""Lark wiring: events -> router -> features; confirm-card callback; owner escalation."""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor

import lark_oapi as lark
from lark_oapi.event.callback.model.p2_card_action_trigger import (
    P2CardActionTrigger, P2CardActionTriggerResponse)

from .config import Config, FeatureCfg
from .core.audit import Audit
from .core.dms import STATUS_NAME, DmsClient
from .core.lark import Lark
from .core.outcome import CONFIRM, DONE, ESCALATE, NOOP, TOKEN_HELP, Ctx, Outcome
from .core.security import RateLimiter, check_access, mask_phone, validate_phone
from .features.reset_pwd import ResetService, confirm_card
from .features.status import StatusService, confirm_card as status_card
from .router import HELP, STATUS, Route, route

log = logging.getLogger(__name__)


class StaffOpsBot:
    def __init__(self, cfg: Config, dms: DmsClient, audit: Audit, lark_api: Lark | None = None):
        self.cfg, self.dms, self.audit = cfg, dms, audit
        self.lark = lark_api or Lark(cfg)
        self.status = StatusService(dms, audit, cfg.status.dry_run)
        self.reset = ResetService(dms, audit, dry_run=cfg.reset.dry_run,
                                  internal_enabled=cfg.internal_enabled,
                                  email_domains=cfg.reset_email_domains,
                                  employee_no_of=self.lark.employee_no,
                                  profile_email_of=self.lark.profile_email,
                                  email_map=cfg.reset_email_map)
        audit.identify = getattr(self.lark, "identity", None)
        self.limiter = RateLimiter(cfg.rate_limit_count, cfg.rate_limit_window_s)
        self._pool = ThreadPoolExecutor(max_workers=4)
        self._seen: set[str] = set()        # Lark may redeliver events
        self._done: set[str] = set()        # card clicks already executed
        self._lock = threading.Lock()

    def _status_user_check(self, open_id: str) -> str | None:
        """The status feature is owner-only by default: OWNER_OPEN_ID (plus STATUS_ALLOWED_OPEN_IDS, if set)."""
        if not self.cfg.status_owner_only:
            return None
        allowed = {x.lower() for x in self.cfg.status.allowed_open_ids}
        if self.cfg.owner_open_id:
            allowed.add(self.cfg.owner_open_id.lower())
        if open_id.lower() in allowed:
            return None
        return "该功能目前仅限管理员使用。" if allowed else "尚未配置管理员（OWNER_OPEN_ID），该功能暂不可用。"

    def _fcfg(self, feature: str) -> FeatureCfg:
        if feature == STATUS:
            # owner-only mode decides WHO via _status_user_check (owner + extras); the generic person
            # whitelist would wrongly exclude the owner whenever extras are configured.
            return replace(self.cfg.status, allowed_open_ids=[]) if self.cfg.status_owner_only else self.cfg.status
        return self.cfg.reset

    # ------------------------------------------------------------------ message event
    def on_message(self, data) -> None:
        msg = data.event.message
        self._log_incoming(data)
        if msg.message_type != "text" or (msg.chat_type == "group" and not msg.mentions):
            return
        with self._lock:
            if msg.message_id in self._seen:
                return
            self._seen.add(msg.message_id)
        self._pool.submit(self._handle, Ctx(data.event.sender.sender_id.open_id, msg.chat_id,
                                            msg.message_id), json.loads(msg.content).get("text", ""))

    @staticmethod
    def _log_incoming(data) -> None:
        """Log every inbound message (any type, any chat), phone numbers masked. Never raises."""
        try:
            msg, sender = data.event.message, data.event.sender.sender_id.open_id
            text = ""
            if msg.message_type == "text":
                text = re.sub(r"\d{7,}", lambda m: mask_phone(m.group(0)), json.loads(msg.content).get("text", ""))
            lag_ms = int(time.time() * 1000) - int(msg.create_time) if getattr(msg, "create_time", None) else -1
            log.info("incoming message: type=%s chat_type=%s sender=%s chat=%s msg=%s lag_ms=%s text=%r",
                     msg.message_type, msg.chat_type, sender, msg.chat_id, msg.message_id, lag_ms, text)
        except Exception:  # noqa: BLE001
            log.exception("failed to log incoming message")

    def _handle(self, ctx: Ctx, text: str) -> None:
        t0 = time.monotonic()
        try:
            self._handle_inner(ctx, text)
        finally:
            log.info("handled msg=%s in %d ms", ctx.message_id, (time.monotonic() - t0) * 1000)

    def _handle_inner(self, ctx: Ctx, text: str) -> None:
        try:
            r = route(text)
            if not r:
                return self.lark.reply(ctx.message_id, HELP)
            fcfg = self._fcfg(r.feature)
            if not fcfg.enabled:
                return self.lark.reply(ctx.message_id, "该功能暂未开通。")
            denied = check_access(fcfg, ctx.chat_id, ctx.requester)
            if denied:
                self.audit.log(feature=r.feature, event="denied", requester=ctx.requester,
                               chat_id=ctx.chat_id, message_id=ctx.message_id, detail=denied)
                return self.lark.reply(ctx.message_id, denied)
            if r.feature == STATUS:
                denied = self._status_user_check(ctx.requester)
                if denied:
                    self.audit.log(feature=r.feature, event="denied", requester=ctx.requester,
                                   chat_id=ctx.chat_id, message_id=ctx.message_id, detail="owner_only")
                    return self.lark.reply(ctx.message_id, denied)
            if r.multi:
                return self.lark.reply(ctx.message_id, "一条消息里有多个手机号，一次只处理一个，请分开发送。")
            if not r.phone:
                return self.lark.reply(ctx.message_id, "没有识别到手机号。\n" + HELP)
            if not self.limiter.allow(ctx.requester):
                self.audit.log(feature=r.feature, event="rate_limited", requester=ctx.requester,
                               chat_id=ctx.chat_id, message_id=ctx.message_id)
                return self.lark.reply(ctx.message_id, "操作过于频繁，请稍后再试。")

            if r.feature == STATUS:
                out = self.status.run(r.phone, r.status, r.dry, ctx)
                if out.kind == CONFIRM and out.data:
                    self.lark.send(ctx.chat_id, "interactive", status_card(out.data, ctx.requester, ctx.chat_id))
                else:
                    self._deliver(out, ctx, r)
            else:
                if r.email:
                    bad = self.reset.check_target_email(r.email, r.phone, ctx)
                    if bad:
                        return self._deliver(bad, ctx, r)
                out, staff = self.reset.prepare(r.phone, r.kind_hint, ctx)
                if out.kind == CONFIRM and staff:
                    phone = validate_phone(r.phone)[0] or r.phone
                    self.lark.send(ctx.chat_id, "interactive", confirm_card(staff, ctx, phone, r.email, r.dry))
                else:
                    self._deliver(out, ctx, r)
        except Exception:  # noqa: BLE001
            log.exception("unhandled error in handler")
            self.lark.dm_owner(f"⚠️ 机器人处理消息时出现未捕获错误，消息 ID：{ctx.message_id}，详见日志。")

    def _deliver(self, out: Outcome, ctx: Ctx, r: Route | None, *, phone: str = "", what: str = "") -> None:
        """Reply to the requester; react on success; DM the owner on anomalies."""
        if out.kind in (DONE, NOOP):
            self.lark.react(ctx.message_id)
        self.lark.reply(ctx.message_id, out.text)
        if out.kind == ESCALATE:
            phone = phone or (r.phone if r and r.phone else "")
            what = what or (f"{r.feature} " + (STATUS_NAME.get(r.status, "") if r.feature == STATUS else "") if r else "")
            self.lark.dm_owner(
                f"⚠️ 需人工处理：{out.owner_note}\n功能：{what.strip()} 手机 {mask_phone(phone) if phone else '-'}\n"
                f"{self.lark.who(ctx.requester, ctx.chat_id)}\n消息 ID：{ctx.message_id}")

    # ------------------------------------------------------------------ card callback
    def on_card(self, data: P2CardActionTrigger) -> P2CardActionTriggerResponse:
        ev = data.event
        value = ev.action.value or {}
        clicker, chat_id, card_msg = ev.operator.open_id, ev.context.open_chat_id, ev.context.open_message_id

        def toast(kind: str, text: str) -> P2CardActionTriggerResponse:
            return P2CardActionTriggerResponse({"toast": {"type": kind, "content": text}})

        act = value.get("act")
        if act not in ("reset", "status"):
            return toast("error", "未知操作")
        if clicker != value.get("requester"):
            return toast("error", "只有发起人本人可以确认。")
        fcfg = self._fcfg(STATUS if act == "status" else "reset")
        denied = check_access(fcfg, chat_id, clicker) or (self._status_user_check(clicker) if act == "status" else None)
        if denied or not fcfg.enabled:
            return toast("error", denied or "该功能暂未开通。")
        key = f"{card_msg}:{value['uid']}"
        with self._lock:
            if key in self._done:
                return toast("info", "已处理过，请勿重复点击。")
            self._done.add(key)
        # must answer within ~3s: do the work in the background
        self._pool.submit(self._do_status if act == "status" else self._do_reset, chat_id, card_msg, clicker, value)
        return toast("info", "处理中，结果稍后在群里通知。")

    def _do_status(self, chat_id: str, card_msg: str, requester: str, value: dict) -> None:
        src = value.get("src") or card_msg            # reply to / react on the ORIGINAL command message
        ctx = Ctx(requester, chat_id, src)
        out = self.status.confirm(value["uid"], value.get("phone", ""), value.get("to", ""), ctx, value.get("ts"))
        if out.kind in (DONE, NOOP):
            self.lark.react(src)
        self.lark.reply(src, out.text)
        if out.kind == ESCALATE:
            self.lark.dm_owner(f"⚠️ 需人工处理：{out.owner_note}\n功能：status 离职 工号 {value.get('no', '')} "
                               f"手机 {mask_phone(value.get('phone', ''))}\n{self.lark.who(requester, chat_id)}\n消息 ID：{src}")

    def _do_reset(self, chat_id: str, card_msg: str, requester: str, value: dict) -> None:
        ctx = Ctx(requester, chat_id, card_msg)
        out = self.reset.execute(value["kind"], value["uid"], value.get("no", ""), value.get("phone", ""), ctx,
                                 value.get("email", ""), bool(value.get("dry")))
        mention = f'<at user_id="{requester}"></at>'
        self.lark.send(chat_id, "text", {"text": f"{mention} {out.text}"})
        if out.kind == ESCALATE:
            self.lark.dm_owner(f"⚠️ 需人工处理：{out.owner_note}\n功能：重置密码 工号 {value.get('no', '')} "
                               f"手机 {mask_phone(value.get('phone', ''))}\n{self.lark.who(requester, chat_id)}")

    # ------------------------------------------------------------------ run
    def keepalive_loop(self) -> None:
        stop = threading.Event()
        while not stop.wait(self.cfg.dms_keepalive_s):
            try:
                self.dms.keepalive()
            except Exception as e:  # noqa: BLE001
                log.warning("keepalive failed: %s", e)
                self.lark.dm_owner(f"⚠️ DMS keepalive 失败（可能登录已失效）：{e}\n{TOKEN_HELP}")
                stop.wait(3600)               # don't spam the owner

    def run(self) -> None:
        if self.cfg.dms_keepalive_s > 0:
            threading.Thread(target=self.keepalive_loop, daemon=True).start()
        handler = (lark.EventDispatcherHandler.builder("", "")
                   .register_p2_im_message_receive_v1(self.on_message)
                   .register_p2_card_action_trigger(self.on_card).build())
        ws = lark.ws.Client(self.cfg.lark_app_id, self.cfg.lark_app_secret, event_handler=handler,
                            domain=self.lark.domain, log_level=lark.LogLevel.INFO)
        ws.start()
