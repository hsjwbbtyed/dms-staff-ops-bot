"""Access control, rate limiting, parsing helpers and audit log."""
from __future__ import annotations

import re
import sqlite3
import threading
import time
from collections import defaultdict, deque

from .config import Config

_MENTION = re.compile(r"@_user_\d+|@\S+")
_PHONE = re.compile(r"\+?\d[\d\s\-()]{6,18}\d")


def extract_phone(text: str) -> str | None:
    """Pull one phone number out of a chat message. Returns digits only, or None."""
    cleaned = _MENTION.sub(" ", text)
    m = _PHONE.search(cleaned)
    if not m:
        return None
    digits = re.sub(r"\D", "", m.group())
    return digits if 7 <= len(digits) <= 15 else None


def mask_email(email: str) -> str:
    local, _, domain = email.partition("@")
    return f"{local[:2]}***@{domain}"


def mask_phone(phone: str) -> str:
    return f"{phone[:3]}***{phone[-4:]}" if len(phone) > 7 else "***"


class RateLimiter:
    def __init__(self, count: int, window_s: int):
        self.count, self.window_s = count, window_s
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        with self._lock:
            q = self._hits[key]
            while q and now - q[0] > self.window_s:
                q.popleft()
            if len(q) >= self.count:
                return False
            q.append(now)
            return True


def check_access(cfg: Config, chat_id: str, open_id: str) -> str | None:
    """Return None if allowed, else a user-facing reason."""
    if not cfg.allowed_chat_ids:
        return f"机器人尚未配置允许的群。当前群 chat_id: {chat_id}（请管理员加入 ALLOWED_CHAT_IDS）"
    if chat_id not in cfg.allowed_chat_ids:
        return "此群未开通该功能。"
    if cfg.allowed_open_ids and open_id not in cfg.allowed_open_ids:
        return "你没有使用该功能的权限。"
    return None


def email_allowed(cfg: Config, email: str) -> bool:
    if not cfg.allowed_email_domains:
        return True
    return email.rsplit("@", 1)[-1].lower() in cfg.allowed_email_domains


class Audit:
    def __init__(self, path: str):
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS audit (
                 ts TEXT, requester_open_id TEXT, chat_id TEXT, email_masked TEXT,
                 phone_masked TEXT, target_user_no TEXT, event TEXT, detail TEXT)""")
        self._conn.commit()

    def log(self, *, requester: str, chat_id: str, event: str, email: str = "",
            phone: str = "", target_user_no: str = "", detail: str = "") -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO audit VALUES (datetime('now'),?,?,?,?,?,?,?)",
                (requester, chat_id, mask_email(email) if email else "",
                 mask_phone(phone) if phone else "", target_user_no, event, detail))
            self._conn.commit()
