"""Thin wrapper over the Lark SDK: reply, react, send, DM, employee lookup."""
from __future__ import annotations

import json
import logging

import lark_oapi as lark
from lark_oapi.api.contact.v3 import GetUserRequest
from lark_oapi.api.im.v1 import (CreateMessageReactionRequest, CreateMessageReactionRequestBody,
                                 CreateMessageRequest, CreateMessageRequestBody, Emoji,
                                 ReplyMessageRequest, ReplyMessageRequestBody)

from ..config import Config

log = logging.getLogger(__name__)


class Lark:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.domain = lark.FEISHU_DOMAIN if cfg.lark_domain == "feishu" else lark.LARK_DOMAIN
        self.client = (lark.Client.builder().app_id(cfg.lark_app_id)
                       .app_secret(cfg.lark_app_secret).domain(self.domain).build())

    def reply(self, message_id: str, text: str) -> None:
        req = (ReplyMessageRequest.builder().message_id(message_id)
               .request_body(ReplyMessageRequestBody.builder()
                             .msg_type("text").content(json.dumps({"text": text})).build()).build())
        resp = self.client.im.v1.message.reply(req)
        if not resp.success():
            log.error("reply failed: %s %s", resp.code, resp.msg)

    def react(self, message_id: str) -> None:
        req = (CreateMessageReactionRequest.builder().message_id(message_id)
               .request_body(CreateMessageReactionRequestBody.builder()
                             .reaction_type(Emoji.builder().emoji_type(self.cfg.done_emoji).build())
                             .build()).build())
        resp = self.client.im.v1.message.reaction.create(req)
        if not resp.success():
            log.error("reaction failed: %s %s", resp.code, resp.msg)

    def send(self, receive_id: str, msg_type: str, content: dict, id_type: str = "chat_id") -> None:
        req = (CreateMessageRequest.builder().receive_id_type(id_type)
               .request_body(CreateMessageRequestBody.builder().receive_id(receive_id)
                             .msg_type(msg_type).content(json.dumps(content)).build()).build())
        resp = self.client.im.v1.message.create(req)
        if not resp.success():
            log.error("send failed: %s %s", resp.code, resp.msg)

    def user_name(self, open_id: str) -> str:
        """Display name for escalation notes; '' when unreadable."""
        try:
            resp = self.client.contact.v3.user.get(
                GetUserRequest.builder().user_id(open_id).user_id_type("open_id").build())
            return (resp.data.user.name or "") if resp.success() and resp.data and resp.data.user else ""
        except Exception:  # noqa: BLE001 - never let a name lookup break an escalation
            return ""

    def chat_label(self, chat_id: str) -> str:
        """Group name, or '私聊' for a p2p chat; falls back to the bare chat_id."""
        try:
            from lark_oapi.api.im.v1 import GetChatRequest
            resp = self.client.im.v1.chat.get(GetChatRequest.builder().chat_id(chat_id).build())
            if resp.success() and resp.data:
                return resp.data.name or ("私聊" if getattr(resp.data, "chat_mode", "") == "p2p" else chat_id)
        except Exception:  # noqa: BLE001
            pass
        return chat_id

    def who(self, open_id: str, chat_id: str) -> str:
        """One block for owner notes: requester name/open_id and where they asked."""
        return (f"发起人：{self.user_name(open_id) or '(读不到姓名)'}（{open_id}）\n"
                f"来自：{self.chat_label(chat_id)}（{chat_id}）")

    def dm_owner(self, text: str) -> None:
        if not self.cfg.owner_open_id:
            log.error("OWNER_OPEN_ID not set; cannot escalate: %s", text)
            return
        self.send(self.cfg.owner_open_id, "text", {"text": text}, id_type="open_id")

    def profile_email(self, open_id: str) -> str | None:
        """Requester's own Lark profile mailbox (enterprise email first, then email)."""
        req = GetUserRequest.builder().user_id(open_id).user_id_type("open_id").build()
        resp = self.client.contact.v3.user.get(req)
        if not resp.success() or not resp.data or not resp.data.user:
            log.error("get user failed: %s %s", resp.code, resp.msg)
            return None
        u = resp.data.user
        return getattr(u, "enterprise_email", None) or getattr(u, "email", None) or None

    def employee_no(self, open_id: str) -> str | None:
        """Requester's Lark 工号 (needs the contact employee-id scope)."""
        req = GetUserRequest.builder().user_id(open_id).user_id_type("open_id").build()
        resp = self.client.contact.v3.user.get(req)
        if not resp.success() or not resp.data or not resp.data.user:
            log.error("get user failed: %s %s", resp.code, resp.msg)
            return None
        return getattr(resp.data.user, "employee_no", None) or None
