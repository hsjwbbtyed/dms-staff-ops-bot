"""Phone parsing/validation, access control, rate limiting."""
from __future__ import annotations

import re
import threading
import time
import unicodedata
from collections import defaultdict, deque

from ..config import FeatureCfg

_MENTION = re.compile(r"@_user_\d+|@\S+")
_PHONE = re.compile(r"\+?\d[\d\s\-()]{2,18}\d")           # loose: also catches typo'd numbers
# Strict US shape: [+1] (123)-456-7890 / 123.456.7890 / 123 456 7890 / 1234567890 ... Lookarounds keep it
# from cutting 10 digits out of a longer run, so "772555000123" still reaches length validation.
_US_PHONE = re.compile(r"(?<![\d])(?:\+?1[\s.\-]*)?\(?(\d{3})\)?[\s.\-/]*(\d{3})[\s.\-/]*(\d{4})(?!\d)")
_DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d"), "-")


def normalize_text(text: str) -> str:
    """NFKC (full-width digits/parens/letters -> ASCII) and every dash variant -> '-'."""
    return unicodedata.normalize("NFKC", text).translate(_DASHES)


def strip_mentions(text: str) -> str:
    return _MENTION.sub(" ", text)


def extract_all_phones(text: str) -> list[str]:
    """Distinct, well-formed US phone numbers in the message (10 digits each), in order of appearance."""
    out: list[str] = []
    for m in _US_PHONE.finditer(strip_mentions(normalize_text(text))):
        d = "".join(m.groups())
        if d[0] not in "01" and d not in out:        # area codes never start with 0/1
            out.append(d)
    return out


def extract_phone_digits(text: str) -> str | None:
    """The phone number in the message (raw digits). Accepts (123)-456-7890, 123.456.7890,
    +1 123 456 7890, full-width digits, en/em dashes ... If nothing is well-formed, falls back to the
    longest digit run so a typo'd number still reaches validation (and a helpful error)."""
    found = extract_all_phones(text)
    if found:
        return found[0]
    runs = [re.sub(r"\D", "", m.group()) for m in _PHONE.finditer(strip_mentions(normalize_text(text)))]
    return max(runs, key=len) if runs else None


def validate_phone(digits: str) -> tuple[str | None, str]:
    """Length check only: 10 digits (a leading 1 on an 11-digit number is dropped)."""
    if len(digits) == 11 and digits[0] == "1":
        digits = digits[1:]
    if len(digits) != 10:
        return None, f"手机号 {digits} 是 {len(digits)} 位，应为 10 位，请核对后重发。"
    return digits, ""


def fmt_phone(phone: str) -> str:
    """1234567890 -> (123) 456-7890 (anything else is returned unchanged)."""
    d = re.sub(r"\D", "", phone)
    return f"({d[:3]}) {d[3:6]}-{d[6:]}" if len(d) == 10 else phone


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
