"""Phone parsing/validation, access control, rate limiting."""
from __future__ import annotations

import re
import threading
import time
from collections import defaultdict, deque

from ..config import FeatureCfg

_MENTION = re.compile(r"@_user_\d+|@\S+")
_PHONE = re.compile(r"\+?\d[\d\s\-()]{2,18}\d")


def strip_mentions(text: str) -> str:
    return _MENTION.sub(" ", text)


def extract_phone_digits(text: str) -> str | None:
    """The digit run in the message that looks most like a phone number (raw, not validated).

    Prefers a 10/11-digit run; otherwise the longest one, so a typo'd number still reaches
    validation, while a date or a count ("2026-11-30", "3个") is not mistaken for the phone."""
    runs = [re.sub(r"\D", "", m.group()) for m in _PHONE.finditer(strip_mentions(text))]
    if not runs:
        return None
    for r in runs:
        if len(r) in (10, 11):
            return r
    return max(runs, key=len)


def validate_phone(digits: str) -> tuple[str | None, str]:
    """Length check only: 10 digits (a leading 1 on an 11-digit number is dropped)."""
    if len(digits) == 11 and digits[0] == "1":
        digits = digits[1:]
    if len(digits) != 10:
        return None, f"手机号 {digits} 是 {len(digits)} 位，应为 10 位，请核对后重发。"
    return digits, ""


def mask_phone(phone: str) -> str:
    return f"{phone[:3]}***{phone[-4:]}" if len(phone) > 7 else "***"


def mask_email(email: str) -> str:
    local, _, domain = email.partition("@")
    return f"{local[:2]}***@{domain}"


def email_allowed(domains: list[str], email: str) -> bool:
    return not domains or email.rsplit("@", 1)[-1].lower() in domains


def check_access(fcfg: FeatureCfg, chat_id: str, open_id: str) -> str | None:
    """None if allowed, else a user-facing reason (per feature whitelist)."""
    if not fcfg.allowed_chat_ids:
        return f"该功能尚未配置允许的群。当前群 chat_id: {chat_id}（请管理员加入白名单）"
    if chat_id not in fcfg.allowed_chat_ids:
        return "此群未开通该功能。"
    if fcfg.allowed_open_ids and open_id not in fcfg.allowed_open_ids:
        return "你没有使用该功能的权限。"
    return None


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
