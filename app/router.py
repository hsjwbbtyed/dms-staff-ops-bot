"""Turn a chat message into a feature call. Keyword based, one place to add features."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .core.dms import ACTIVE, EXTERNAL, INTERNAL, LEFT
from .core.security import extract_phone_digits, strip_mentions

STATUS, RESET, GRANT = "status", "reset_pwd", "menu_grant"
CHANGE_PHONE, CHANGE_PHONE_CONFIRM = "change_phone", "change_phone_confirm"

# Taken from the raw text BEFORE mentions are stripped (strip_mentions would eat "@domain").
_EMAIL = re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+")
# Any of these means "reset a password": 重置 / 重置密码 / 密码重置 / 重设 / 重设密码 / reset / reset password / reset pwd / resetpwd
# Lark turns "phone email" into a markdown link [visible](mailto:hidden). The hidden target can differ from
# what the user typed/sees, so only the visible text is ever parsed.
_MAILTO = re.compile(r"\[([^\]]*)\]\(mailto:[^)]*\)")
_GRANT_WORD = re.compile(r"加权限|开权限|添加权限|分配权限|开通权限|菜单权限")
_RESET_WORD = re.compile(r"重置|重设|\breset(?:\s*(?:password|pwd))?\b|\bresetpwd\b", re.I)
_CHANGE_PHONE_WORD = re.compile(r"改手机号")
_CAPTCHA_WORD = re.compile(r"验证码|captcha", re.I)


@dataclass(frozen=True)
class Route:
    feature: str
    phone: str | None            # raw digits, validated later by the feature
    status: str = ""             # status feature: target status
    dry: bool = False
    kind_hint: str | None = None  # reset: force EXTERNAL / INTERNAL
    email: str = ""              # reset: destination mailbox typed in the command (lower-cased), "" = none
    site: str = ""               # grant: 所属组织 name, e.g. DFW01
    rest: str = ""               # grant: "<菜单系统> <菜单名>", resolved by the feature against DMS
    new_phone: str | None = None  # change_phone: raw digits of the new number
    captcha: str = ""             # change_phone_confirm: the SMS code the requester typed back


HELP = ("用法：\n"
        "· @我 离职 <手机号> / @我 在职 <手机号>：修改外部员工在职状态\n"
        "· @我 重置 <手机号>：重置密码（可加 内部/外部 指定类型），新密码发到你登记的邮箱\n"
        "· @我 重置 <手机号> <邮箱>：重置外部员工密码并发到指定邮箱\n"
        "  重置 也可写成 重置密码 / 密码重置 / 重设 / reset / reset password（大小写、空格不敏感，手机号与邮箱顺序不限）\n"
        "· @我 加权限 <站点> <菜单系统> <菜单名>：给该站点的单站点临时工批量加菜单权限（如 加权限 DFW01 站点PDA 站点签入）\n"
        "· @我 <旧手机号> 改手机号 <新手机号>：修改司机（外部员工）手机号，验证码会发到新手机号\n"
        "  收到验证码后回复：验证码 <验证码> 完成修改\n"
        "加上 dry / 试运行 只预览不修改。")


def route(text: str) -> Route | None:
    text = _MAILTO.sub(r"\1", text)
    m = _EMAIL.search(text)
    email = m.group().lower() if m else ""
    if m:                                   # keep the email's digits out of phone extraction
        text = text[:m.start()] + " " + text[m.end():]
    t = strip_mentions(text)
    dry = "试运行" in t or bool(re.search(r"\bdry\b", t, re.I))
    g = _GRANT_WORD.search(t)
    if g:
        words = re.sub(r"试运行|\bdry\b", " ", t[:g.start()] + " " + t[g.end():], flags=re.I).split()
        return Route(GRANT, None, dry=dry, site=words[0] if words else "", rest=" ".join(words[1:]))
    cap_m = _CAPTCHA_WORD.search(t)
    if cap_m:
        code_m = re.search(r"\d{3,8}", t)
        return Route(CHANGE_PHONE_CONFIRM, None, captcha=code_m.group() if code_m else "")
    cp_m = _CHANGE_PHONE_WORD.search(t)
    if cp_m:
        before, after = t[:cp_m.start()], t[cp_m.end():]
        return Route(CHANGE_PHONE, extract_phone_digits(before), dry=dry, new_phone=extract_phone_digits(after))
    reset = bool(_RESET_WORD.search(t))
    left = "离职" in t
    active = any(k in t for k in ("在职", "复职", "恢复"))
    phone = extract_phone_digits(text)
    if phone is None and email:
        # "1121202600shijie@gofo.com" (no space): the mailbox regex swallowed the phone. Only peel the
        # digits off when no other phone exists, so a real mailbox that starts with digits is never cut.
        g = re.match(r"(\d{7,})(?=[a-z_])(.+)", email)
        if g:
            phone, email = g.group(1), g.group(2)
    if reset and not (left or active):
        hint = INTERNAL if "内部" in t else EXTERNAL if "外部" in t else None
        return Route(RESET, phone, dry=dry, kind_hint=hint, email=email)
    if not reset and left != active:
        return Route(STATUS, phone, status=LEFT if left else ACTIVE, dry=dry)
    return None
