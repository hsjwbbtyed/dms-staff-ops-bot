"""Thin wrapper over the Lark SDK: reply, react, send, DM, employee lookup."""
from __future__ import annotations

import contextvars
import json
import logging
import threading
import time

import lark_oapi as lark
from lark_oapi.api.contact.v3 import GetUserRequest
from lark_oapi.api.im.v1 import (ListChatRequest, CreateMessageReactionRequest, CreateMessageReactionRequestBody,
                                 CreateMessageRequest, CreateMessageRequestBody, Emoji,
                                 ReplyMessageRequest, ReplyMessageRequestBody, DeleteMessageRequest,
                                 PatchMessageRequest, PatchMessageRequestBody)

from ..config import Config

log = logging.getLogger(__name__)


SILENT: contextvars.ContextVar[bool] = contextvars.ContextVar("lark_silent", default=False)


class Lark:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.domain = lark.FEISHU_DOMAIN if cfg.lark_domain == "feishu" else lark.LARK_DOMAIN
        self.client = (lark.Client.builder().app_id(cfg.lark_app_id)
                       .app_secret(cfg.lark_app_secret).domain(self.domain).build())

    def group_chats(self) -> dict[str, str]:
        """{chat_id: name} of every group the bot is in. Raises RuntimeError if Lark refuses (never returns a partial list)."""
        out: dict[str, str] = {}
        token = None
        for _ in range(20):
            b = ListChatRequest.builder().page_size(100)
            if token:
                b = b.page_token(token)
            r = self.client.im.v1.chat.list(b.build())
            if not r.success():
                raise RuntimeError(f"chat list failed: {r.code} {(r.msg or '')[:120]}")
            for c in r.data.items or []:
                out[c.chat_id] = c.name or ""
            token = r.data.page_token
            if not r.data.has_more:
                break
        return out

    def chat_member_ids(self, chat_id: str) -> set[str]:
        """open_ids of everyone in a group (the bot must be in it). Raises RuntimeError if Lark refuses."""
        from lark_oapi.api.im.v1 import GetChatMembersRequest
        out: set[str] = set()
        token = None
        for _ in range(50):
            b = GetChatMembersRequest.builder().chat_id(chat_id).member_id_type("open_id").page_size(100)
            if token:
                b = b.page_token(token)
            r = self.client.im.v1.chat_members.get(b.build())
            if not r.success():
                raise RuntimeError(f"chat members failed: {r.code} {(r.msg or '')[:120]}")
            out |= {m.member_id for m in r.data.items or [] if m.member_id}
            token = r.data.page_token
            if not r.data.has_more:
                break
        return out

    def bot_open_id(self) -> str | None:
        """The bot's own open_id (GET /open-apis/bot/v3/info), cached once known. None if it cannot be read."""
        if getattr(self, "_bot_open_id", None):
            return self._bot_open_id
        try:
            req = (lark.BaseRequest.builder().http_method(lark.HttpMethod.GET).uri("/open-apis/bot/v3/info")
                   .token_types({lark.AccessTokenType.TENANT}).build())
            resp = self.client.request(req)
            self._bot_open_id = (json.loads(resp.raw.content).get("bot") or {}).get("open_id") or None
        except Exception:  # noqa: BLE001
            log.exception("could not read the bot's own open_id")
            self._bot_open_id = None
        return self._bot_open_id

    sentlog = None          # set by the bot: every message we send is noted here so 撤回消息 can delete it

    def _note(self, resp, reply_to: str = "", chat_id: str = "", track: bool = True) -> None:
        try:
            data = getattr(resp, "data", None)
            if track and self.sentlog and data is not None:
                self.sentlog.record_sent(getattr(data, "message_id", "") or "", getattr(data, "chat_id", "") or chat_id, reply_to)
        except Exception:  # noqa: BLE001 - bookkeeping must never break a reply
            log.exception("could not note the sent message")

    def recall(self, message_id: str) -> bool:
        """Delete a message this bot sent. False when Lark refuses (too old, already gone, not ours)."""
        resp = self.client.im.v1.message.delete(DeleteMessageRequest.builder().message_id(message_id).build())
        if not resp.success():
            log.error("recall failed: %s %s", resp.code, resp.msg)
        return bool(resp.success())

    def reply(self, message_id: str, text: str, track: bool = True) -> None:
        if SILENT.get():                      # a message picked up without an @: errors and "not found" stay silent
            log.info("silent (no @) reply suppressed: %s", text[:80].replace("\n", " "))
            return
        req = (ReplyMessageRequest.builder().message_id(message_id)
               .request_body(ReplyMessageRequestBody.builder()
                             .msg_type("text").content(json.dumps({"text": text})).build()).build())
        resp = self.client.im.v1.message.reply(req)
        if not resp.success():
            log.error("reply failed: %s %s", resp.code, resp.msg)
        else:
            self._note(resp, reply_to=message_id, track=track)

    def react(self, message_id: str, emoji: str = "") -> None:
        """The 完成 emoji by default; `emoji` for another one (the 收到 "got it" emoji when a form or card was only opened)."""
        req = (CreateMessageReactionRequest.builder().message_id(message_id)
               .request_body(CreateMessageReactionRequestBody.builder()
                             .reaction_type(Emoji.builder().emoji_type(emoji or self.cfg.done_emoji).build())
                             .build()).build())
        resp = self.client.im.v1.message_reaction.create(req)
        if not resp.success():
            log.error("reaction failed: %s %s", resp.code, resp.msg)

    def send(self, receive_id: str, msg_type: str, content: dict, id_type: str = "chat_id", reply_to: str = "") -> bool:
        """True when Lark accepted the message (callers that promise something to a person check it)."""
        req = (CreateMessageRequest.builder().receive_id_type(id_type)
               .request_body(CreateMessageRequestBody.builder().receive_id(receive_id)
                             .msg_type(msg_type).content(json.dumps(content, ensure_ascii=False)).build()).build())   # CJK as UTF-8: half the bytes against Feishu's ~30 KB card limit
        resp = self.client.im.v1.message.create(req)
        if not resp.success():
            log.error("send failed: %s %s", resp.code, resp.msg)
            return False
        self._note(resp, reply_to=reply_to, chat_id=receive_id if id_type == "chat_id" else "")
        return True

    def send_card_id(self, chat_id: str, card: dict) -> str:
        """Send an interactive card and return its message id ("" = not sent): a card that is updated afterwards (progress)."""
        req = (CreateMessageRequest.builder().receive_id_type("chat_id")
               .request_body(CreateMessageRequestBody.builder().receive_id(chat_id).msg_type("interactive")
                             .content(json.dumps(card, ensure_ascii=False)).build()).build())
        resp = self.client.im.v1.message.create(req)
        if not resp.success():
            log.error("send failed: %s %s", resp.code, resp.msg)
            return ""
        self._note(resp, chat_id=chat_id)
        return str(getattr(getattr(resp, "data", None), "message_id", "") or "")

    def update_card(self, message_id: str, card: dict) -> bool:
        """Replace the content of a card this bot sent (the card needs config.update_multi = true). Never raises."""
        try:
            req = (PatchMessageRequest.builder().message_id(message_id)
                   .request_body(PatchMessageRequestBody.builder().content(json.dumps(card, ensure_ascii=False)).build()).build())
            resp = self.client.im.v1.message.patch(req)
            if not resp.success():
                log.warning("card update failed: %s %s", resp.code, resp.msg)
                return False
            return True
        except Exception:  # noqa: BLE001 - a progress bar is a courtesy, never fail the job over it
            log.exception("card update raised")
            return False

    _TTL_S = 3600

    def _cached(self, key: str, fetch):
        """Tiny TTL cache: audit rows repeat the same few lookups for every command."""
        cache = self.__dict__.setdefault("_cache", {})
        hit = cache.get(key)
        if hit and time.time() - hit[0] < self._TTL_S:
            return hit[1]
        value = fetch()
        if value:                       # never cache a failed/empty lookup
            cache[key] = (time.time(), value)
        return value

    def profile(self, open_id: str) -> dict:
        """{'name', 'employee_no'} of a Lark user; fields are '' when the app may not read them."""
        def fetch() -> dict:
            try:
                resp = self.client.contact.v3.user.get(
                    GetUserRequest.builder().user_id(open_id).user_id_type("open_id").build())
                if resp.success() and resp.data and resp.data.user:
                    u = resp.data.user
                    return {"name": getattr(u, "name", "") or "", "employee_no": getattr(u, "employee_no", "") or ""}
            except Exception:  # noqa: BLE001 - audit must never break because a lookup failed
                log.exception("profile lookup failed")
            return {}
        return self._cached("u:" + open_id, fetch) or {"name": "", "employee_no": ""}

    MAX_DEPTS, MAX_USERS = 400, 20000

    def directory(self) -> list[dict]:
        """Everybody in the company directory the app may see: [{open_id, name, en_name, nickname, employee_no}]. Walks the
        department tree once and keeps the result for an hour; [] (never cached) when the app has no directory permission."""
        def fetch() -> list[dict]:
            from lark_oapi.api.contact.v3 import ChildrenDepartmentRequest, FindByDepartmentUserRequest
            users: dict[str, dict] = {}
            depts = ["0"]
            try:
                token = ""
                while len(depts) < self.MAX_DEPTS:
                    b = ChildrenDepartmentRequest.builder().department_id("0").fetch_child(True).page_size(50) \
                        .department_id_type("open_department_id")
                    resp = self.client.contact.v3.department.children(b.page_token(token).build() if token else b.build())
                    if not resp.success():
                        log.error("department list failed: %s %s", resp.code, resp.msg)
                        break
                    depts += [d.open_department_id for d in (resp.data.items or []) if getattr(d, "open_department_id", None)]
                    if not resp.data.has_more:
                        break
                    token = resp.data.page_token
                for dep in depts[:self.MAX_DEPTS]:
                    token = ""
                    while len(users) < self.MAX_USERS:
                        b = FindByDepartmentUserRequest.builder().department_id(dep).department_id_type("open_department_id") \
                            .user_id_type("open_id").page_size(50)
                        resp = self.client.contact.v3.user.find_by_department(b.page_token(token).build() if token else b.build())
                        if not resp.success():
                            log.error("user list failed: %s %s", resp.code, resp.msg)
                            break
                        for u in resp.data.items or []:
                            users[u.open_id] = {"open_id": u.open_id, "name": getattr(u, "name", "") or "",
                                                "en_name": getattr(u, "en_name", "") or "", "nickname": getattr(u, "nickname", "") or "",
                                                "employee_no": getattr(u, "employee_no", "") or ""}
                        if not resp.data.has_more:
                            break
                        token = resp.data.page_token
            except Exception:  # noqa: BLE001 - the directory is a convenience: typed numbers still work
                log.exception("directory walk failed")
            return list(users.values())
        with self.__dict__.setdefault("_dir_lock", threading.Lock()):       # two requests at once walk the tree once
            return self._cached("directory", fetch) or []

    def identity(self, open_id: str, chat_id: str) -> dict:
        """Who + where, for the operation log."""
        p = self.profile(open_id)
        label = self._cached("c:" + chat_id, lambda: self.chat_label(chat_id) if chat_id else "")
        return {"name": p["name"], "employee_no": p["employee_no"], "chat_name": label or ""}

    def user_name(self, open_id: str) -> str:
        """Display name for escalation notes; '' when unreadable."""
        return self.profile(open_id)["name"]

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

    def dm_owner(self, text: str) -> bool:
        if not self.cfg.owner_open_id:
            log.error("OWNER_OPEN_ID not set; cannot escalate: %s", text)
            return False
        return self.send(self.cfg.owner_open_id, "text", {"text": text}, id_type="open_id")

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
