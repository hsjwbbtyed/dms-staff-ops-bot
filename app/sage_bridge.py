"""Sage 入口：业务在群里 @Sage 发本机器人的指令，由本机器人照常处理，消息 / 卡片以 Sage 的身份发出。

为什么：IT 想把群里的入口收到 Sage 一处（业务只认一个机器人），但功能和交互形式都保持本机器人原样。
做法：同一个进程里再建一个 StaffOpsBot，DMS 登录、审计库、撤回快照、限流、故障提醒都和主实例共用；
只把它的「发消息」换成 SageLark —— reply / send / react / recall 经 Sage 的本机代理发出。
读通讯录（姓名、工号、邮箱）、给 owner 的私信仍用本应用（OWNER_OPEN_ID 是本应用的 open_id）。

身份换算：open_id 按应用隔离。Sage 转来的人一律是 union_id，这里用本应用通讯录换成本应用的 open_id，
所以白名单、IT 群成员、「只有发起人本人可以确认」这些判断全部照旧。发出去的文字 / 卡片里出现的本应用 open_id
（@ 某人）换成 union_id，Sage 那边再换成它自己的 open_id；按钮 value 里的 open_id 不动（点击回来时比对用）。

接口（只听 127.0.0.1，请求头 X-Sage-Key = SAGE_BRIDGE_KEY_FILE 里的密钥）：
  POST /sage/event  {chat_id, chat_type, message_id, sender_union, text, parent_id?, create_time?}
                    → {"claimed": true/false}。归不归本机器人由本机器人自己判：_should_handle 通过、
                      route() 认出了一个具体功能（菜单 / 帮助 / 认不出 → false，Sage 自己答）。认了就照常处理。
  POST /sage/card   {operator_union, chat_id, message_id, value, form_value?} → 卡片回调响应（toast），Sage 原样回给飞书
  GET  /sage/health → {"ok": true}
Sage 侧的代理：POST SAGE_BRIDGE_PROXY_URL {op: reply|send|react|recall, ...} → {"ok", "message_id", "chat_id"}。

开关：SAGE_BRIDGE_PORT 不设 = 不启用（行为和没有这个文件时完全一样）。
"""
from __future__ import annotations

import copy
import hmac
import json
import logging
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace as NS

import httpx
import lark_oapi as lark
from lark_oapi.api.contact.v3 import GetUserRequest

from .core.lark import Lark
from .router import CHANGE_PHONE_CONFIRM, CREATE_EXT, GRANT, HELP_CMD, MENU_CMD, QUERY_ORG, RECALL_MSG, UNDO, route

log = logging.getLogger(__name__)

SAGE_BOT = "sage"                      # stands for "the bot that was @-mentioned" on a message Sage forwards
OU_RE = re.compile(r"\bou_[0-9a-f]{32}\b")
ON_RE = re.compile(r"\bon_[0-9a-f]{32}\b")
DEFAULT_PROXY = "http://127.0.0.1:8100/internal/staffops/lark"
DEFAULT_KEY_FILE = "~/.sage_bridge_key"


class Ids:
    """本应用 open_id ↔ union_id（通讯录接口，带缓存；查不到返回 None，不缓存失败）。"""

    def __init__(self, client):
        self.client = client
        self._ou2on: dict[str, str] = {}
        self._on2ou: dict[str, str] = {}
        self._lock = threading.Lock()

    def _get(self, uid: str, id_type: str):
        try:
            resp = self.client.contact.v3.user.get(GetUserRequest.builder().user_id(uid).user_id_type(id_type).build())
            if resp.success() and resp.data and resp.data.user:
                return resp.data.user
            log.warning("sage bridge: contact lookup failed (%s): %s %s", id_type, resp.code, (resp.msg or "")[:80])
        except Exception:  # noqa: BLE001
            log.exception("sage bridge: contact lookup failed (%s)", id_type)
        return None

    def _put(self, ou: str, on: str) -> None:
        with self._lock:
            self._ou2on[ou], self._on2ou[on] = on, ou

    def on_of(self, ou: str) -> str | None:
        if not ou:
            return None
        hit = self._ou2on.get(ou)
        if hit:
            return hit
        u = self._get(ou, "open_id")
        on = getattr(u, "union_id", None) if u else None
        if on:
            self._put(ou, on)
        return on

    def ou_of(self, on: str) -> str | None:
        if not on:
            return None
        hit = self._on2ou.get(on)
        if hit:
            return hit
        u = self._get(on, "union_id")
        ou = getattr(u, "open_id", None) if u else None
        if ou:
            self._put(ou, on)
        return ou


class SageLark(Lark):
    """Lark with the outgoing half going through Sage. Reads (contact, chat names, group lists) stay on this app."""

    def __init__(self, cfg, proxy_url: str, key: str, ids: Ids | None = None, http=None):
        super().__init__(cfg)
        self.proxy_url, self._key = proxy_url, key
        self.ids = ids or Ids(self.client)
        self._http = http or httpx

    # ---- who is "the bot" on a forwarded message
    def bot_open_id(self) -> str | None:
        return SAGE_BOT

    # ---- id rewriting for what people see
    def _out(self, s: str) -> str:
        return OU_RE.sub(lambda m: self.ids.on_of(m.group(0)) or m.group(0), s or "")

    def _card_out(self, obj):
        """Rewrite ids in everything people see; button values (what comes back on a click) stay as they are."""
        if isinstance(obj, dict):
            return {k: (v if k == "value" else self._card_out(v)) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self._card_out(v) for v in obj]
        if isinstance(obj, str):
            return self._out(obj)
        return obj

    def _call(self, op: str, **body) -> dict:
        try:
            r = self._http.post(self.proxy_url, json={"op": op, **body}, headers={"X-Service-Key": self._key},
                                timeout=20.0)
            d = r.json()
            if not d.get("ok"):
                log.error("sage proxy %s refused: %s", op, str(d.get("error"))[:200])
            return d
        except Exception:  # noqa: BLE001
            log.exception("sage proxy %s failed", op)
            return {}

    def _note_sent(self, d: dict, reply_to: str = "", chat_id: str = "", track: bool = True) -> None:
        try:
            if track and self.sentlog and d.get("message_id"):
                self.sentlog.record_sent(d["message_id"], d.get("chat_id") or chat_id, reply_to)
        except Exception:  # noqa: BLE001
            log.exception("could not note the sent message")

    # ---- the outgoing half
    def reply(self, message_id: str, text: str, track: bool = True) -> None:
        d = self._call("reply", message_id=message_id, msg_type="text", content={"text": self._out(text)})
        if d.get("ok"):
            self._note_sent(d, reply_to=message_id, track=track)

    def send(self, receive_id: str, msg_type: str, content: dict, id_type: str = "chat_id", reply_to: str = "") -> bool:
        if id_type == "open_id":
            if self.cfg.owner_open_id and receive_id.lower() == self.cfg.owner_open_id.lower():
                return super().send(receive_id, msg_type, content, id_type=id_type, reply_to=reply_to)   # owner notes: this app
            on = self.ids.on_of(receive_id)
            if not on:
                log.error("sage bridge: cannot DM %s through Sage (no union_id)", receive_id)
                return False
            receive_id, id_type = on, "union_id"
        content = self._card_out(content)
        d = self._call("send", receive_id=receive_id, id_type=id_type, msg_type=msg_type, content=content,
                       reply_to=reply_to)
        if not d.get("ok"):
            return False
        self._note_sent(d, reply_to=reply_to, chat_id=receive_id if id_type == "chat_id" else "")
        return True

    def react(self, message_id: str) -> None:
        self._call("react", message_id=message_id, emoji=self.cfg.done_emoji)

    def recall(self, message_id: str) -> bool:
        return bool(self._call("recall", message_id=message_id).get("ok"))


def _response_dict(resp) -> dict:
    """P2CardActionTriggerResponse → plain dict for Sage to hand back to Lark."""
    try:
        return json.loads(lark.JSON.marshal(resp) or "{}")
    except Exception:  # noqa: BLE001
        log.exception("sage bridge: could not serialise the card response")
        return {"toast": {"type": "error", "content": "处理失败，请重试。"}}


_ASKING = re.compile(r"[?？吗么呢怎啥什为哪谁]")      # "…怎么关账号？" is a question, not the bare command word
_NO_TARGET_OK = frozenset({GRANT, CHANGE_PHONE_CONFIRM, UNDO, QUERY_ORG, RECALL_MSG, CREATE_EXT})


def actionable(r, text: str) -> bool:
    """A command we should take from Sage: it names someone (phone / 工号 / name / batch), or it is a feature that needs
    no number, or it is just the command word (which opens our form card). Anything else that merely contains one of our
    keywords — "司机离职了怎么关账号？" — is a question for Sage, not "没有识别到手机号" from us."""
    from .bot import _BARE_FORM
    if r.feature in _NO_TARGET_OK or r.phone or r.job or r.phones or r.name or r.batch or r.targets:
        return True
    bare = re.sub(r"@_user_\d+|\s", "", text or "")
    return bool(_BARE_FORM.get((r.feature, bool(r.remove))) or _BARE_FORM.get((r.feature, False))) \
        and len(bare) <= 8 and not re.search(r"[\d*]", bare) and not _ASKING.search(bare)


class SageEntry:
    """The two things Sage forwards: a message that @-mentioned Sage, and a click on a card Sage sent for us."""

    def __init__(self, bot, ids: Ids):
        self.bot, self.ids = bot, ids

    def event(self, body: dict) -> dict:
        text = str(body.get("text") or "")
        ou = self.ids.ou_of(str(body.get("sender_union") or ""))
        if not ou or not text.strip() or not body.get("message_id") or not body.get("chat_id"):
            return {"claimed": False, "why": "no sender" if not ou else "empty"}
        created = body.get("create_time") or str(int(time.time() * 1000))
        msg = NS(message_id=body["message_id"], message_type="text", chat_type=body.get("chat_type") or "group",
                 chat_id=body["chat_id"], content=json.dumps({"text": text}), create_time=str(created),
                 mentions=[NS(id=NS(open_id=SAGE_BOT))], parent_id=body.get("parent_id") or "")
        data = NS(event=NS(message=msg, sender=NS(sender_id=NS(open_id=ou))))
        if not self.bot._should_handle(data):
            return {"claimed": False, "why": "not allowed"}
        r = route(text)
        if not r or r.feature in (MENU_CMD, HELP_CMD):
            return {"claimed": False, "why": "not a command"}
        if not actionable(r, text):
            return {"claimed": False, "why": "no target"}
        self.bot.on_message(data)
        return {"claimed": True, "feature": r.feature}

    def card(self, body: dict) -> dict:
        ou = self.ids.ou_of(str(body.get("operator_union") or "")) or ""
        action = NS(value=body.get("value") or {}, form_value=body.get("form_value") or None)
        data = NS(event=NS(action=action, operator=NS(open_id=ou),
                           context=NS(open_chat_id=body.get("chat_id") or "", open_message_id=body.get("message_id") or "")))
        return _response_dict(self.bot.on_card(data))


def _handler(entry: SageEntry, key: str):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *_a):              # the base class prints every request to stderr
            pass

        def _send(self, code: int, obj: dict) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _authed(self) -> bool:
            if self.headers.get("X-Forwarded-For") or self.client_address[0] not in ("127.0.0.1", "::1"):
                return False                       # local callers only, never through a proxy
            return bool(key) and hmac.compare_digest(self.headers.get("X-Sage-Key", ""), key)

        def do_GET(self):  # noqa: N802
            if self.path != "/sage/health":
                return self._send(404, {"ok": False})
            if not self._authed():
                return self._send(401, {"ok": False})
            return self._send(200, {"ok": True})

        def do_POST(self):  # noqa: N802
            if not self._authed():
                return self._send(401, {"ok": False})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(min(n, 1_000_000)) or b"{}")
            except Exception:  # noqa: BLE001
                return self._send(400, {"ok": False, "error": "bad json"})
            try:
                if self.path == "/sage/event":
                    return self._send(200, entry.event(body))
                if self.path == "/sage/card":
                    return self._send(200, entry.card(body))
            except Exception:  # noqa: BLE001
                log.exception("sage bridge: %s failed", self.path)
                return self._send(500, {"ok": False})
            return self._send(404, {"ok": False})
    return H


def _read_key(path: str) -> str:
    try:
        return open(os.path.expanduser(path), encoding="utf-8").read().strip()
    except OSError:
        return ""


def build(main_bot, proxy_url: str, key: str, ids: Ids | None = None, http=None):
    """A second StaffOpsBot that answers through Sage, sharing everything stateful with the main one."""
    from .bot import StaffOpsBot
    sage_lark = SageLark(main_bot.cfg, proxy_url, key, ids=ids, http=http)
    identify = getattr(main_bot.audit, "identify", None)
    sb = StaffOpsBot(main_bot.cfg, main_bot.dms, main_bot.audit, sage_lark)
    main_bot.audit.identify = identify            # the constructor re-points it; keep the main bot's lookup
    sb.alerts = main_bot.alerts                   # faults reach the owner through the main bot's alert loop
    sb.limiter = main_bot.limiter                 # one rate limit per person, whichever bot they ask
    sb.version = main_bot.version
    return sb, SageEntry(sb, sage_lark.ids)


def start_from_env(main_bot) -> ThreadingHTTPServer | None:
    port = os.getenv("SAGE_BRIDGE_PORT", "").strip()
    if not port:
        return None
    key = _read_key(os.getenv("SAGE_BRIDGE_KEY_FILE", DEFAULT_KEY_FILE))
    if not key:
        log.error("sage bridge: SAGE_BRIDGE_PORT set but no key in %s; not started",
                  os.getenv("SAGE_BRIDGE_KEY_FILE", DEFAULT_KEY_FILE))
        return None
    _sb, entry = build(main_bot, os.getenv("SAGE_BRIDGE_PROXY_URL", DEFAULT_PROXY).strip() or DEFAULT_PROXY, key)
    srv = ThreadingHTTPServer(("127.0.0.1", int(port)), _handler(entry, key))
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, name="sage-bridge", daemon=True).start()
    log.info("sage bridge: listening on 127.0.0.1:%s, proxy %s", port, os.getenv("SAGE_BRIDGE_PROXY_URL", DEFAULT_PROXY))
    return srv
