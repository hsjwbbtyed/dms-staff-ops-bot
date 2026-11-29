"""Lark bot: long-connection event handling and the reset flow.

Flow:
  @bot 重置 <手机号>
    -> access check + rate limit
    -> DMS search by phone
    -> confirmation card (masked info) per match
    -> requester clicks confirm (only the requester may)
    -> email looked up from the *clicker's* Lark profile, never from message text
    -> DMS resetPwd + sendUserPwd, result posted to chat, audit logged
"""
from __future__ import annotations

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor

import lark_oapi as lark
from lark_oapi.api.contact.v3 import GetUserRequest
from lark_oapi.api.im.v1 import (CreateMessageRequest, CreateMessageRequestBody,
                                 ReplyMessageRequest, ReplyMessageRequestBody)
from lark_oapi.event.callback.model.p2_card_action_trigger import (
    P2CardActionTrigger, P2CardActionTriggerResponse)

from .config import Config
from .dms import DmsClient, DmsError, DmsRateLimited, Staff
from .security import (Audit, RateLimiter, check_access, email_allowed, extract_phone,
                       mask_email, mask_phone)

log = logging.getLogger(__name__)

HELP = "用法：@我 重置 <手机号>，例如：@我 重置 2562778382"


class ResetBot:
    def __init__(self, cfg: Config, dms: DmsClient, audit: Audit):
        self.cfg, self.dms, self.audit = cfg, dms, audit
        self.limiter = RateLimiter(cfg.rate_limit_count, cfg.rate_limit_window_s)
        self.domain = lark.FEISHU_DOMAIN if cfg.lark_domain == "feishu" else lark.LARK_DOMAIN
        self.client = (lark.Client.builder().app_id(cfg.lark_app_id)
                       .app_secret(cfg.lark_app_secret).domain(self.domain).build())
        self._pool = ThreadPoolExecutor(max_workers=4)
        self._done: set[str] = set()          # (message_id:uid) already executed -> no double click
        self._done_lock = threading.Lock()

    # ------------------------------------------------------------------ Lark helpers
    def _reply(self, message_id: str, text: str) -> None:
        req = (ReplyMessageRequest.builder().message_id(message_id)
               .request_body(ReplyMessageRequestBody.builder()
                             .msg_type("text").content(json.dumps({"text": text})).build()).build())
        resp = self.client.im.v1.message.reply(req)
        if not resp.success():
            log.error("reply failed: %s %s", resp.code, resp.msg)

    def _send_chat(self, chat_id: str, msg_type: str, content: dict) -> None:
        req = (CreateMessageRequest.builder().receive_id_type("chat_id")
               .request_body(CreateMessageRequestBody.builder().receive_id(chat_id)
                             .msg_type(msg_type).content(json.dumps(content)).build()).build())
        resp = self.client.im.v1.message.create(req)
        if not resp.success():
            log.error("send failed: %s %s", resp.code, resp.msg)

    def _get_email(self, open_id: str) -> str | None:
        """Needs contact scope for user email; prefers the enterprise mailbox."""
        req = GetUserRequest.builder().user_id(open_id).user_id_type("open_id").build()
        resp = self.client.contact.v3.user.get(req)
        if not resp.success() or not resp.data or not resp.data.user:
            log.error("get user failed: %s %s", resp.code, resp.msg)
            return None
        u = resp.data.user
        return getattr(u, "enterprise_email", None) or getattr(u, "email", None)

    # ------------------------------------------------------------------ message event
    def on_message(self, data) -> None:
        msg = data.event.message
        open_id = data.event.sender.sender_id.open_id
        log.info("INCOMING [%s/%s] %s", msg.chat_type, msg.message_type, msg.content)
        if msg.message_type != "text":
            return
        # In groups only react when the bot is @-mentioned (Lark already filters by scope,
        # but be explicit for p2p chats / other scopes).
        if msg.chat_type == "group" and not msg.mentions:
            return
        self._pool.submit(self._handle_message, msg.chat_id, msg.message_id, open_id,
                          json.loads(msg.content).get("text", ""))

    def _handle_message(self, chat_id: str, message_id: str, open_id: str, text: str) -> None:
        try:
            denied = check_access(self.cfg, chat_id, open_id)
            if denied:
                self.audit.log(requester=open_id, chat_id=chat_id, event="denied", detail=denied)
                return self._reply(message_id, denied)

            phone = extract_phone(text)
            if not phone:
                return self._reply(message_id, HELP)

            if not self.limiter.allow(open_id):
                self.audit.log(requester=open_id, chat_id=chat_id, event="local_rate_limited",
                               phone=phone)
                return self._reply(message_id, "操作过于频繁，请稍后再试。")

            staff = self.dms.search_by_phone(phone)
            self.audit.log(requester=open_id, chat_id=chat_id, event="search", phone=phone,
                           detail=f"{len(staff)} result(s)")
            if not staff:
                return self._reply(message_id, f"未找到手机号 {mask_phone(phone)} 对应的外部员工。")
            for s in staff[:5]:
                self._send_chat(chat_id, "interactive", self._confirm_card(s, open_id, phone))
        except DmsError as e:
            log.exception("DMS error")
            self.audit.log(requester=open_id, chat_id=chat_id, event="search_error", detail=str(e))
            self._reply(message_id, "DMS 查询失败，请稍后再试或联系管理员。")
        except Exception:
            log.exception("unhandled error")
            self._reply(message_id, "机器人内部错误，请联系管理员。")

    # ------------------------------------------------------------------ cards
    @staticmethod
    def _confirm_card(s: Staff, requester: str, phone: str) -> dict:
        active = s.status == "0"
        body = (f"**姓名**：{s.name_masked}\n**工号**：{s.user_no}\n**手机**：{s.phone_masked}\n"
                f"**站点/分组**：{s.group_names}\n**岗位**：{s.post_name}\n"
                f"**状态**：{'在职' if active else '非在职（status=' + s.status + '）'}\n\n"
                "确认后将重置该员工密码，并把新密码发送到**你本人**的企业邮箱。")
        elements: list[dict] = [{"tag": "div", "text": {"tag": "lark_md", "content": body}}]
        if active:
            elements.append({"tag": "action", "actions": [{
                "tag": "button", "type": "danger",
                "text": {"tag": "plain_text", "content": "确认重置并发送到我的邮箱"},
                "value": {"act": "reset", "uid": s.user_id_str, "no": s.user_no,
                          "requester": requester, "phone": phone}}]})
        return {"config": {"wide_screen_mode": True},
                "header": {"title": {"tag": "plain_text", "content": "重置外部员工密码"},
                           "template": "orange"},
                "elements": elements}

    # ------------------------------------------------------------------ card callback
    def on_card(self, data: P2CardActionTrigger) -> P2CardActionTriggerResponse:
        ev = data.event
        value = ev.action.value or {}
        clicker = ev.operator.open_id
        chat_id = ev.context.open_chat_id
        message_id = ev.context.open_message_id

        def toast(kind: str, text: str) -> P2CardActionTriggerResponse:
            return P2CardActionTriggerResponse({"toast": {"type": kind, "content": text}})

        if value.get("act") != "reset":
            return toast("error", "未知操作")
        if clicker != value.get("requester"):
            return toast("error", "只有发起人本人可以确认。")
        denied = check_access(self.cfg, chat_id, clicker)
        if denied:
            return toast("error", denied)

        key = f"{message_id}:{value['uid']}"
        with self._done_lock:
            if key in self._done:
                return toast("info", "已处理过，请勿重复点击。")
            self._done.add(key)

        # Card callbacks must answer within ~3s: do the work in the background.
        self._pool.submit(self._do_reset, chat_id, clicker, value)
        return toast("info", "处理中，结果稍后在群里通知。")

    def _do_reset(self, chat_id: str, requester: str, value: dict) -> None:
        phone, user_no, uid = value.get("phone", ""), value.get("no", ""), value["uid"]
        mention = f'<at user_id="{requester}"></at>'
        email = ""
        try:
            email = self._get_email(requester) or ""
            if not email:
                self.audit.log(requester=requester, chat_id=chat_id, event="no_email",
                               phone=phone, target_user_no=user_no)
                return self._send_chat(chat_id, "text", {"text": f"{mention} 读取不到你的邮箱，无法发送。请联系管理员。"})
            if not email_allowed(self.cfg, email):
                self.audit.log(requester=requester, chat_id=chat_id, event="email_domain_denied",
                               email=email, phone=phone, target_user_no=user_no)
                return self._send_chat(chat_id, "text", {"text": f"{mention} 你的邮箱域名不在允许范围内。"})

            self.dms.reset_and_send(uid, email)
            self.audit.log(requester=requester, chat_id=chat_id, event="reset_ok", email=email,
                           phone=phone, target_user_no=user_no)
            self._send_chat(chat_id, "text", {"text": f"{mention} 工号 {user_no} 的密码已重置，新密码已发送到 {mask_email(email)}。"})
        except DmsRateLimited:
            self.audit.log(requester=requester, chat_id=chat_id, event="dms_rate_limited",
                           email=email, phone=phone, target_user_no=user_no)
            self._send_chat(chat_id, "text", {"text": f"{mention} DMS 提示请求过于频繁，请稍后再试。"})
        except Exception as e:
            log.exception("reset failed")
            self.audit.log(requester=requester, chat_id=chat_id, event="reset_error",
                           email=email, phone=phone, target_user_no=user_no, detail=str(e))
            self._send_chat(chat_id, "text", {"text": f"{mention} 重置失败，请联系管理员（不要重复点击）。"})

    # ------------------------------------------------------------------ run
    def run(self) -> None:
        handler = (lark.EventDispatcherHandler.builder("", "")
                   .register_p2_im_message_receive_v1(self.on_message)
                   .register_p2_card_action_trigger(self.on_card).build())
        ws = lark.ws.Client(self.cfg.lark_app_id, self.cfg.lark_app_secret,
                            event_handler=handler, domain=self.domain,
                            log_level=lark.LogLevel.INFO)
        ws.start()
