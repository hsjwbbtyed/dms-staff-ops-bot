"""Phone parsing/validation, access control, rate limiting."""
from __future__ import annotations

import re
import threading
import unicodedata
import time
from collections import defaultdict, deque

from ..config import FeatureCfg

_MENTION = re.compile(r"@_user_\d+|@\S+")
PHONE_RE = re.compile(r"\+?\d[\d\s\-()]{2,}\d")      # a run of digits as typed: no upper length limit

# Not a validity rule: DMS also has 6-digit employee numbers (工号) and the router must tell the two kinds of number apart.
# A number of this many digits or more is an account / phone number whatever its length (labour workers' accounts are typed
# by hand and run to 11, 12, 15 digits); a shorter one is read as an employee number. Nothing is ever rejected for its length.
MIN_PHONE_DIGITS = 10


def looks_like_phone(digits: str) -> bool:
    return len(digits) >= MIN_PHONE_DIGITS


_DASHES = {ord(c): "-" for c in "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d\u00ad"}
_INVISIBLE = {ord(c): None for c in "\u200b\u200c\u200d\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2060\ufeff"}


def clean_text(text: str) -> str:
    """What people paste is not what they see: non-breaking hyphens / en dashes in "(555) 010\u20111234", invisible
    left-to-right marks Lark puts around numbers, no-break spaces, full-width digits and brackets. Turn all of that
    into the plain characters the parsers expect (full-width -> ASCII via NFKC, every dash -> "-", invisibles gone)."""
    return unicodedata.normalize("NFKC", text).translate(_INVISIBLE).translate(_DASHES)


_GLUED = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{3,})(\d{6,})|(\d{6,})([A-Za-z]{3,})(?![A-Za-z0-9])")


def _unglue(text: str) -> str:
    """"find9296342631" / "reset9296342631" / "9296342631find": a word (3+ letters) stuck to a long number gets a space.
    Short prefixes (GL700001) and ids with a few digits (DFW01, LDJ-M88) are left alone."""
    return _GLUED.sub(lambda m: f"{m.group(1)} {m.group(2)}" if m.group(1) else f"{m.group(3)} {m.group(4)}", text)


def strip_mentions(text: str) -> str:
    return _unglue(_MENTION.sub(" ", clean_text(text)))


def extract_phone_digits(text: str) -> str | None:
    """First digit run in the message (raw, not validated)."""
    m = PHONE_RE.search(strip_mentions(text))
    return re.sub(r"\D", "", m.group()) if m else None


MIN_PHONE_DIGITS, MAX_PHONE_DIGITS = 5, 20


def validate_phone(digits: str) -> tuple[str | None, str]:
    """No length rule. The account number is whatever digits the person typed (labour workers' accounts are typed by hand
    and are often longer than 10 digits), and it is searched exactly as written. A US "1" + 10 digits is still found
    without the 1 (see DmsClient.search_*_by_phone and same_phone); the number itself is never rewritten here."""
    d = re.sub(r"\D", "", digits or "")
    if not d:
        return None, "没有识别到手机号，请把号码发完整。"
    return d, ""


def mask_phone(phone: str) -> str:
    return f"{phone[:3]}***{phone[-4:]}" if len(phone) > 7 else "***"


def mask_email(email: str) -> str:
    local, _, domain = email.partition("@")
    return f"{local[:2]}***@{domain}"


def email_allowed(domains: list[str], email: str) -> bool:
    return not domains or email.rsplit("@", 1)[-1].lower() in domains


def check_access(fcfg: FeatureCfg, chat_id: str, open_id: str, bot_allowed: list[str] | tuple = (),
                 trusted_any_chat: bool = False) -> str | None:
    """None if allowed, else a user-facing reason (per feature whitelist).
    trusted_any_chat: a person named in BOT_ALLOWED_OPEN_IDS may use an enabled feature in ANY chat (the chat
    whitelist is waived for them only; the feature's own open-id list still applies). Opt-in, never implied."""
    if trusted_any_chat and bot_allowed and open_id.lower() in bot_allowed:
        if fcfg.allowed_open_ids and open_id not in fcfg.allowed_open_ids:
            return "你没有使用该功能的权限。"
        return None
    if not fcfg.allowed_chat_ids:
        return f"该功能尚未配置允许的群。当前群 chat_id: {chat_id}（请管理员加入白名单）"
    if chat_id not in fcfg.allowed_chat_ids:
        return f"此群未开通该功能。当前群 chat_id: {chat_id}（请管理员加入白名单）"
    if bot_allowed and open_id.lower() not in bot_allowed:      # bot-wide allowlist (e.g. IT team only)
        return "你没有使用该机器人的权限。"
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
            if len(self._hits) > 2000:                    # forget people who have been quiet for a whole window
                for k in [k for k, v in self._hits.items() if not v or now - v[-1] > self.window_s]:
                    del self._hits[k]
            return True


def restrict_file_mode(path: str) -> list[str]:
    """chmod 600 the SQLite file and its -wal/-shm/-journal companions (they hold raw employee records, task data and
    open_ids): owner only. SQLite gives new -wal/-shm files the mode of the main file. Returns the paths changed."""
    import os
    changed = []
    for suffix in ("", "-wal", "-shm", "-journal"):
        f = path + suffix
        try:
            if os.path.isfile(f) and (os.stat(f).st_mode & 0o777) != 0o600:
                os.chmod(f, 0o600)
                changed.append(f)
        except OSError:
            pass                                              # not ours to chmod: the log line below is the only warning
    return changed
