"""Turn a chat message into a feature call. Keyword based, one place to add features."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .core.dms import ACTIVE, EXTERNAL, INTERNAL, LEFT
from .core.security import extract_phone_digits, strip_mentions

STATUS, RESET = "status", "reset_pwd"

# Taken from the raw text BEFORE mentions are stripped (strip_mentions would eat "@domain").
_EMAIL = re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+")
_RESET_EN = re.compile(r"^\s*reset\b", re.I)


@dataclass(frozen=True)
class Route:
    feature: str
    phone: str | None            # raw digits, validated later by the feature
    status: str = ""             # status feature: target status
    dry: bool = False
    kind_hint: str | None = None  # reset: force EXTERNAL / INTERNAL
    email: str = ""              # reset: destination mailbox typed in the command (lower-cased), "" = none


HELP = ("用法：\n"
        "· @我 离职 <手机号> / @我 在职 <手机号>：修改外部员工在职状态\n"
        "· @我 重置 <手机号>：重置密码（可加 内部/外部 指定类型），新密码发到你登记的邮箱\n"
        "· @我 reset <手机号> <邮箱>：重置外部员工密码并发到指定邮箱（大小写、空格不敏感）\n"
        "加上 dry / 试运行 只预览不修改。")


def route(text: str) -> Route | None:
    m = _EMAIL.search(text)
    email = m.group().lower() if m else ""
    if m:                                   # keep the email's digits out of phone extraction
        text = text[:m.start()] + " " + text[m.end():]
    t = strip_mentions(text)
    reset = "重置" in t or bool(_RESET_EN.match(t))
    left = "离职" in t
    active = any(k in t for k in ("在职", "复职", "恢复"))
    dry = "试运行" in t or bool(re.search(r"\bdry\b", t, re.I))
    phone = extract_phone_digits(text)
    if reset and not (left or active):
        hint = INTERNAL if "内部" in t else EXTERNAL if "外部" in t else None
        return Route(RESET, phone, dry=dry, kind_hint=hint, email=email)
    if not reset and left != active:
        return Route(STATUS, phone, status=LEFT if left else ACTIVE, dry=dry)
    return None
