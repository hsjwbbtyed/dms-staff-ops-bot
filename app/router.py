"""Turn a chat message into a feature call. Keyword based, one place to add features."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .core.dms import ACTIVE, EXTERNAL, INTERNAL, LEFT
from .core.security import extract_phone_digits, strip_mentions

HELP_CMD = "help"
STATUS, RESET, GRANT, FLEET, FLEET_REMOVE, QUERY = ("status", "reset_pwd", "menu_grant", "fleet_add", "fleet_remove",
                                                    "query")
CHANGE_PHONE, CHANGE_PHONE_CONFIRM = "change_phone", "change_phone_confirm"

# Taken from the raw text BEFORE mentions are stripped (strip_mentions would eat "@domain").
_EMAIL = re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+")
# Any of these means "reset a password": 重置 / 重置密码 / 密码重置 / 重设 / 重设密码 / reset / reset password / reset pwd / resetpwd
# Lark turns "phone email" into a markdown link [visible](mailto:hidden). The hidden target can differ from
# what the user typed/sees, so only the visible text is ever parsed.
_MAILTO = re.compile(r"\[([^\]]*)\]\(mailto:[^)]*\)")
_GRANT_WORD = re.compile(r"加权限|开权限|添加权限|分配权限|开通权限|菜单权限")
# read-only; only when nothing else matched. A lone 查 counts ("查 1121202600", "查1121202600") but not inside a
# word (检查 / 排查): no CJK character right before or after it.
_QUERY_WORD = re.compile(r"查询|查看|查一下|查找|查查|搜索|检索|看看|看下|(?<![\u4e00-\u9fff])[查搜](?![\u4e00-\u9fff])"
                         r"|\b(?:query|select|search|find|lookup)\b", re.I)
# "772 555 0001", "(772) 555-0001", "+1 772-555-0001" -> "7725550001" (11 digits with a leading 1 lose it, as in validate_phone)
# the separators after a country code are only consumed when there really is a "1" / "+1" (never the space before the number)
_SPACED_PHONE = re.compile(r"(?<![\d*])(?:\+?1[\s\-.]*)?\(?(\d{3})\)?[\s\-.]*(\d{3})[\s\-.]*(\d{4})(?!\d)")
_HELP_WORD = re.compile(r"^\W*(?:帮助|help|用法|怎么用|\?|？)\W*$", re.I)     # the whole message is just "帮助"
_MASKED = re.compile(r"\d[\d\-]*\*{2,}[\d\-]*\d")      # "112***2600": a number copied from a masked display
_CJK_NO = r"(?<![\u4e00-\u9fff]){}(?![\u4e00-\u9fff])"                 # a lone character, not inside a word
_REMOVE_WORD = re.compile(r"移出|移除|去掉|删除|删掉|移走|撤掉|" + _CJK_NO.format("删") + r"|\b(?:remove|delete)\b",
                          re.I)                                          # reverse of 添加; checked first
_FILLER_SUFFIX = ("权限", "角色", "岗位")        # "manager权限" -> "manager" (only when glued to another word)
_FILLER = {"权限", "角色", "岗位", "职位", "站点", "车队", "组织", "一个", "的", "给", "把", "为"}   # words people add around a command
_ADD_WORD = re.compile(r"添加|加入|新增|增加|新加|追加|加角色|加岗位|分配角色|分配岗位|" + _CJK_NO.format("加"))        # after _GRANT_WORD: "添加权限 …" is the menu feature
_RESET_WORD = re.compile(r"重置|重设|\breset(?:\s*(?:password|pwd))?\b|\bresetpwd\b", re.I)
_CHANGE_PHONE_WORD = re.compile(r"改手机号")
_CAPTCHA_WORD = re.compile(r"验证码|captcha", re.I)


def _phone_word(w: str) -> str | None:
    """A whitespace-separated word that is a phone number (10 digits, or 11 with a leading 1 which is dropped): its digits."""
    if not re.fullmatch(r"\+?[\d\-().]{10,16}", w):
        return None
    d = re.sub(r"\D", "", w)
    if len(d) == 11 and d[0] == "1":              # US country code, same rule as validate_phone
        d = d[1:]
    return d if len(d) == 10 else None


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
    phones: tuple[str, ...] = ()  # grant: phone numbers given instead of a site (raw digits, in order, de-duplicated)
    words: tuple[str, ...] = ()   # fleet_add: the non-phone words (organisation name and post, any order)
    new_phone: str | None = None  # change_phone: raw digits of the new number
    captcha: str = ""             # change_phone_confirm: the SMS code the requester typed back


HELP_LINES = {          # one short line per feature; the bot lists only the features that are switched on
    "query": "· 查 <手机号>：看这个人现在的站点、岗位和权限",
    "fleet": "· 添加 / 移除 <手机号> <组织或车队> <岗位>：给司机加或去掉一个岗位（顺序不限）",
    # Hidden on purpose (the command itself works; its usage is not advertised):
    # "grant": "· 加权限 <站点> <菜单系统> <菜单名>：给该站点的单站点临时工批量加菜单（写手机号则只给这几个人），顺序不限",
    "reset": "· 重置 <手机号> [邮箱]：重置密码",
    "status": "· 离职 / 在职 <手机号>：改外部员工在职状态",
    "change_phone": "· 改手机号 <旧号> <新号>：改司机手机号（顺序不限，可用「旧」「新」标出），之后回复 验证码 <码>",
}
UNKNOWN = "没看懂这条指令。发「帮助」查看用法。"


def help_text(enabled=None) -> str:
    lines = [v for k, v in HELP_LINES.items() if enabled is None or k in enabled]
    return "\n".join(["用法（@我 + 指令，手机号写完整 10 位）：", *lines, "后面加 dry 只预览，不修改。"])


HELP = help_text()


def _trim_suffix(w: str) -> str:
    for suf in _FILLER_SUFFIX:
        if w.endswith(suf) and len(w) > len(suf):
            return w[: -len(suf)]
    return w


_OLD_MARK = {"旧", "原", "旧号", "原号", "旧手机号", "原手机号", "old", "from"}
_NEW_MARK = {"新", "新号", "新手机号", "new", "to"}


def _old_new(before: str, after: str) -> tuple[str | None, str | None]:
    """The two numbers of a change-phone command in any order: a number right after 旧/原/old is the old one, after
    新/new the new one; unmarked numbers are filled in the order written (old first), so "A 改手机号 B",
    "改手机号 A B" and "A B 改手机号" all mean A -> B. A single unmarked number keeps its positional meaning:
    before the keyword = old, after it = new."""
    items = [(w.lower(), side) for side, part in (("b", before), ("a", after))
             for w in re.sub(r"[,，、;；]", " ", part).split()]
    old = new = None
    unmarked: list[tuple[str, str]] = []
    for i, (w, side) in enumerate(items):
        d = _phone_word(w)
        if not d:
            continue
        mark = items[i - 1][0] if i else ""
        if mark in _OLD_MARK and old is None:
            old = d
        elif mark in _NEW_MARK and new is None:
            new = d
        else:
            unmarked.append((d, side))
    if old is None and new is None and len(unmarked) == 1:
        d, side = unmarked[0]
        return (d, None) if side == "b" else (None, d)
    for d, _side in unmarked:
        if old is None:
            old = d
        elif new is None:
            new = d
    return old, new


def _squash(s: str) -> str:
    return _SPACED_PHONE.sub(lambda m: m.group(1) + m.group(2) + m.group(3), s)


def route(text: str) -> Route | None:
    text = _MAILTO.sub(r"\1", text)
    m = _EMAIL.search(text)
    email = m.group().lower() if m else ""
    if m:                                   # keep the email's digits out of phone extraction
        text = text[:m.start()] + " " + text[m.end():]
    t = _squash(strip_mentions(text))
    if _HELP_WORD.match(t):
        return Route(HELP_CMD, None)
    dry = "试运行" in t or bool(re.search(r"\bdry\b", t, re.I))
    g = _GRANT_WORD.search(t)
    if g:
        words = re.sub(r"试运行|\bdry\b", " ", t[:g.start()] + " " + t[g.end():], flags=re.I).split()
        words = [w for w in re.sub(r"[,，、;；]", " ", " ".join(words)).split()]
        phones = tuple(dict.fromkeys(d for w in words if (d := _phone_word(w))))
        plain = tuple(w for w in words if not _phone_word(w))      # site / system / menu words, any order (the service sorts them out)
        if phones:                                # "加权限 站点PDA 站点签入 7725550001 7725550002"
            return Route(GRANT, None, dry=dry, rest=" ".join(plain), phones=phones, words=plain)
        return Route(GRANT, None, dry=dry, site=words[0] if words else "", rest=" ".join(words[1:]), words=plain)
    cap_m = _CAPTCHA_WORD.search(t)
    if cap_m:
        code_m = re.search(r"\d{3,8}", t)
        return Route(CHANGE_PHONE_CONFIRM, None, captcha=code_m.group() if code_m else "")
    cp_m = _CHANGE_PHONE_WORD.search(t)
    if cp_m:
        before, after = t[:cp_m.start()], t[cp_m.end():]
        old, new = _old_new(before, after)
        return Route(CHANGE_PHONE, old or extract_phone_digits(before), dry=dry,
                     new_phone=new or extract_phone_digits(after))
    rm = _REMOVE_WORD.search(t)
    if rm:                                        # "移出 <手机号> LDJ-M88 [driver]", any order
        ws = re.sub(r"试运行|\bdry\b", " ", t[:rm.start()] + " " + t[rm.end():], flags=re.I)
        ws = re.sub(r"[,，、;；]", " ", ws).split()
        phones = tuple(dict.fromkeys(d for w in ws if (d := _phone_word(w))))
        return Route(FLEET_REMOVE, phones[0] if phones else None, dry=dry, phones=phones,
                     words=tuple(_trim_suffix(w) for w in ws if not _phone_word(w) and w not in _FILLER))
    a = _ADD_WORD.search(t)
    if a:                                         # "添加 <手机号> LDJ-M88 Driver", any order
        ws = re.sub(r"试运行|\bdry\b", " ", t[:a.start()] + " " + t[a.end():], flags=re.I)
        ws = re.sub(r"[,，、;；]", " ", ws).split()
        phones = tuple(dict.fromkeys(d for w in ws if (d := _phone_word(w))))
        return Route(FLEET, phones[0] if phones else None, dry=dry, phones=phones,
                     words=tuple(_trim_suffix(w) for w in ws if not _phone_word(w) and w not in _FILLER))
    reset = bool(_RESET_WORD.search(t))
    left = "离职" in t
    active = any(k in t for k in ("在职", "复职", "恢复"))
    phone = extract_phone_digits(t)                # t: mentions stripped first, then spaced numbers squashed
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
    if not reset and not left and not active and _QUERY_WORD.search(t):
        return Route(QUERY, None if _MASKED.search(t) else phone)    # a masked number is not a phone number
    return None
