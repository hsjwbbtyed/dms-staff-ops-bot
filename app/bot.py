"""Lark wiring: events -> router -> features; confirm-card callback; owner escalation."""
from __future__ import annotations

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor

import lark_oapi as lark
from lark_oapi.event.callback.model.p2_card_action_trigger import (
    P2CardActionTrigger, P2CardActionTriggerResponse)

from .config import Config, FeatureCfg
from .core.audit import Audit
from .core.dms import STATUS_NAME, DmsClient
from .core.lark import Lark
from .core.outcome import CONFIRM, DONE, ESCALATE, NOOP, Ctx, Outcome
from .core.security import RateLimiter, check_access, mask_phone, validate_phone
from .features.provision import ProvisionService, parse_request, provision_card
from .features.reset_pwd import ResetService, confirm_card
from .features.status import StatusService
from .router import HELP, PROVISION, STATUS, Route, route

log = logging.getLogger(__name__)


class StaffOpsBot:
    def __init__(self, cfg: Config, dms: DmsClient, audit: Audit, lark_api: Lark | None = None):
        self.cfg, self.dms, self.audit = cfg, dms, audit
        self.lark = lark_api or Lark(cfg)
        self.status = StatusService(dms, audit, cfg.status.dry_run)
        self.reset = ResetService(dms, audit, dry_run=cfg.reset.dry_run,
                                  internal_enabled=cfg.internal_enabled,
                                  email_domains=cfg.reset_email_domains,
                                  employee_no_of=self.lark.employee_no)
        self.provision = ProvisionService(dms, audit, dry_run=cfg.provision.dry_run,
                                          requester_email=self.reset._requester_email)
        self.limiter = RateLimiter(cfg.rate_limit_count, cfg.rate_limit_window_s)
        self._pool = ThreadPoolExecutor(max_workers=4)
        self._seen: set[str] = set()        # Lark may redeliver events
        self._done: set[str] = set()        # card clicks already executed
        self._lock = threading.Lock()

    def _fcfg(self, feature: str) -> FeatureCfg:
        return {STATUS: self.cfg.status, PROVISION: self.cfg.provision}.get(feature, self.cfg.reset)

    # ------------------------------------------------------------------ message event
    def on_message(self, data) -> None:
        msg = data.event.message
        if msg.message_type != "text" or (msg.chat_type == "group" and not msg.mentions):
            return
        with self._lock:
            if msg.message_id in self._seen:
                return
            self._seen.add(msg.message_id)
        self._pool.submit(self._handle, Ctx(data.event.sender.sender_id.open_id, msg.chat_id,
                                            msg.message_id), json.loads(msg.content).get("text", ""))

    def _handle(self, ctx: Ctx, text: str) -> None:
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
            if r.feature == PROVISION:       # phone is optional here: it is filled in on the form
                return self.lark.send(ctx.chat_id, "interactive",
                                      provision_card(parse_request(r.text, r.phone), ctx))
            if not r.phone:
                return self.lark.reply(ctx.message_id, "没有识别到手机号。\n" + HELP)
            if not self.limiter.allow(ctx.requester):
                self.audit.log(feature=r.feature, event="rate_limited", requester=ctx.requester,
                               chat_id=ctx.chat_id, message_id=ctx.message_id)
                return self.lark.reply(ctx.message_id, "操作过于频繁，请稍后再试。")

            if r.feature == STATUS:
                out = self.status.run(r.phone, r.status, r.dry, ctx)
                self._deliver(out, ctx, r)
            else:
                out, staff = self.reset.prepare(r.phone, r.kind_hint, ctx)
                if out.kind == CONFIRM and staff:
                    phone = validate_phone(r.phone)[0] or r.phone
                    self.lark.send(ctx.chat_id, "interactive", confirm_card(staff, ctx, phone))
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
                f"发起人 open_id：{ctx.requester}\n群 chat_id：{ctx.chat_id}\n消息 ID：{ctx.message_id}")

    # ------------------------------------------------------------------ card callback
    def on_card(self, data: P2CardActionTrigger) -> P2CardActionTriggerResponse:
        ev = data.event
        value = ev.action.value or {}
        clicker, chat_id, card_msg = ev.operator.open_id, ev.context.open_chat_id, ev.context.open_message_id

        def toast(kind: str, text: str) -> P2CardActionTriggerResponse:
            return P2CardActionTriggerResponse({"toast": {"type": kind, "content": text}})

        act = value.get("act")
        if act not in ("reset", "provision"):
            return toast("error", "未知操作")
        if clicker != value.get("requester"):
            return toast("error", "只有发起人本人可以确认。")
        fcfg = self.cfg.provision if act == "provision" else self.cfg.reset
        denied = check_access(fcfg, chat_id, clicker)
        if denied or not fcfg.enabled:
            return toast("error", denied or "该功能暂未开通。")
        if act == "provision":
            form = dict(getattr(ev.action, "form_value", None) or {})
            if not (form.get("name") and form.get("phone") and form.get("station") and form.get("perms")):
                return toast("error", "请填写完整：姓名、手机号、站点、权限。")
            if not self.limiter.allow(clicker):
                return toast("error", "操作过于频繁，请稍后再试。")
            key = f"{card_msg}:provision"
            with self._lock:
                if key in self._done:
                    return toast("info", "已处理过，请勿重复提交。")
                self._done.add(key)
            self._pool.submit(self._do_provision, chat_id, card_msg, clicker, form)
            return toast("info", "处理中，结果稍后在群里通知。")
        key = f"{card_msg}:{value['uid']}"
        with self._lock:
            if key in self._done:
                return toast("info", "已处理过，请勿重复点击。")
            self._done.add(key)
        self._pool.submit(self._do_reset, chat_id, card_msg, clicker, value)   # must answer within ~3s
        return toast("info", "处理中，结果稍后在群里通知。")

    def _do_provision(self, chat_id: str, card_msg: str, requester: str, form: dict) -> None:
        ctx = Ctx(requester, chat_id, card_msg)
        out = self.provision.execute(form, ctx)
        self.lark.send(chat_id, "text", {"text": f'<at user_id="{requester}"></at> {out.text}'})
        if out.kind == ESCALATE:
            self.lark.dm_owner(f"⚠️ 需人工处理：{out.owner_note}\n功能：新增临时工 站点 {form.get('station', '')} "
                               f"手机 {mask_phone(str(form.get('phone', '')))}\n发起人 open_id：{requester}\n群 chat_id：{chat_id}")

    def _do_reset(self, chat_id: str, card_msg: str, requester: str, value: dict) -> None:
        ctx = Ctx(requester, chat_id, card_msg)
        out = self.reset.execute(value["kind"], value["uid"], value.get("no", ""), value.get("phone", ""), ctx)
        mention = f'<at user_id="{requester}"></at>'
        self.lark.send(chat_id, "text", {"text": f"{mention} {out.text}"})
        if out.kind == ESCALATE:
            self.lark.dm_owner(f"⚠️ 需人工处理：{out.owner_note}\n功能：重置密码 工号 {value.get('no', '')} "
                               f"手机 {mask_phone(value.get('phone', ''))}\n发起人 open_id：{requester}\n群 chat_id：{chat_id}")

    # ------------------------------------------------------------------ run
    def keepalive_loop(self) -> None:
        stop = threading.Event()
        while not stop.wait(self.cfg.dms_keepalive_s):
            try:
                self.dms.keepalive()
            except Exception as e:  # noqa: BLE001
                log.warning("keepalive failed: %s", e)
                self.lark.dm_owner(f"⚠️ DMS keepalive 失败（可能登录已失效）：{e}")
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
