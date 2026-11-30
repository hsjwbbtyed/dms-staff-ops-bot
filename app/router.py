"""Turn a chat message into a feature call. Keyword based, one place to add features."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .core.dms import ACTIVE, EXTERNAL, INTERNAL, LEFT
from .core.security import extract_all_phones, extract_phone_digits, normalize_text, strip_mentions

STATUS, RESET = "status", "reset_pwd"

# Taken from the raw text BEFORE mentions are stripped (strip_mentions would eat "@domain").
_EMAIL = re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+")
# Any of these means "reset a password": 重置 / 重置密码 / 密码重置 / 重设 / 重设密码 / reset / reset password / reset pwd / resetpwd
# Lark turns "phone email" into a markdown link [visible](mailto:hidden). The hidden target can differ from
# what the user typed/sees, so only the visible text is ever parsed.
_MAILTO = re.compile(r"\[([^\]]*)\]\(mailto:[^)]*\)")
_RESET_WORD = re.compile(r"重置|重设|\breset(?:\s*(?:password|pwd))?\b|\bresetpwd\b", re.I)


# --- status intent -------------------------------------------------------------------------------
# Matched on the message with ALL whitespace removed, so "改 在 职", "改在职7725550001" and
# "7725550001改在职" all work. Negations are rewritten first: "不在职" means left, "未离职" means active.
_NEG_TO_LEFT = re.compile(r"(?:不再|不是|已经不|已不|不|未|没有|没|非)在职")
_NEG_TO_ACTIVE = re.compile(r"(?:不是|没有|没|未|不)离职")
_LEFT_WORDS = ("离职", "离岗", "离开", "辞职", "辞退", "解雇", "开除", "终止合作", "停用", "禁用", "下线",
               "不干了", "走人")
_ACTIVE_WORDS = ("在职", "复职", "恢复", "复工", "返岗", "回岗", "重新入职", "重新上岗", "返聘", "激活", "启用")
_LEFT_EN = re.compile(r"\b(?:deactivate|disable|terminate[d]?|resign(?:ed)?|quit|fired|offboard|left|leave)\b", re.I)
_ACTIVE_EN = re.compile(r"\b(?:reactivate|activate|enable|reinstate|rehire|re-?hire|active|back to work)\b", re.I)
_PASSWORD = re.compile(r"密码|\bpassword\b|\bpwd\b", re.I)


def status_intent(t: str) -> tuple[bool, bool]:
    """(means_left, means_active) for a status command; both True/False => ambiguous / not a status command."""
    c = re.sub(r"\s+", "", t)
    c = _NEG_TO_LEFT.sub("离职", c)
    c = _NEG_TO_ACTIVE.sub("在职", c)
    left = any(w in c for w in _LEFT_WORDS) or bool(_LEFT_EN.search(t))
    active = any(w in c for w in _ACTIVE_WORDS) or bool(_ACTIVE_EN.search(t))
    return left, active


@dataclass(frozen=True)
class Route:
    feature: str
    phone: str | None            # raw digits, validated later by the feature
    status: str = ""             # status feature: target status
    dry: bool = False
    kind_hint: str | None = None  # reset: force EXTERNAL / INTERNAL
    email: str = ""              # reset: destination mailbox typed in the command (lower-cased), "" = none
    multi: bool = False          # the message contains more than one phone number


HELP = ("用法：\n"
        "· @我 改离职 <手机号> / @我 改在职 <手机号>：修改外部员工的在职状态（改离职会先弹确认卡片；顺序、空格不限，\n"
        "  也认 辞职/复职/恢复/停用/激活 等说法；手机号可写成 (123)-456-7890、123.456.7890 等）\n"
        "· @我 重置 <手机号>：重置密码（可加 内部/外部 指定类型），新密码发到你登记的邮箱\n"
        "· @我 重置 <手机号> <邮箱>：重置外部员工密码并发到指定邮箱\n"
        "  重置 也可写成 重置密码 / 密码重置 / 重设 / reset / reset password（大小写、空格不敏感，手机号与邮箱顺序不限）\n"
        "加上 dry / 试运行 只预览不修改。")


def route(text: str) -> Route | None:
    text = normalize_text(_MAILTO.sub(r"\1", text))     # full-width chars, odd dashes -> plain ASCII
    m = _EMAIL.search(text)
    email = m.group().lower() if m else ""
    if m:                                   # keep the email's digits out of phone extraction
        text = text[:m.start()] + " " + text[m.end():]
    t = strip_mentions(text)
    reset = bool(_RESET_WORD.search(t))
    left, active = status_intent(t)
    dry = "试运行" in t or bool(re.search(r"\bdry\b", t, re.I))
    phone = extract_phone_digits(text)
    multi = len(extract_all_phones(text)) > 1
    if phone is None and email:
        # "1121202600shijie@gofo.com" (no space): the mailbox regex swallowed the phone. Only peel the
        # digits off when no other phone exists, so a real mailbox that starts with digits is never cut.
        g = re.match(r"(\d{7,})(?=[a-z_])(.+)", email)
        if g:
            phone, email = g.group(1), g.group(2)
    if reset and not (left or active):
        hint = INTERNAL if "内部" in t else EXTERNAL if "外部" in t else None
        return Route(RESET, phone, dry=dry, kind_hint=hint, email=email, multi=multi)
    if not reset and left != active and not _PASSWORD.search(t):
        return Route(STATUS, phone, status=LEFT if left else ACTIVE, dry=dry, multi=multi)
    return None
