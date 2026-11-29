"""Turn a chat message into a feature call. Keyword based, one place to add features."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .core.dms import ACTIVE, EXTERNAL, INTERNAL, LEFT
from .core.security import extract_phone_digits, strip_mentions
from .features.provision import is_provision_request

STATUS, RESET, PROVISION = "status", "reset_pwd", "provision"


@dataclass(frozen=True)
class Route:
    feature: str
    phone: str | None            # raw digits, validated later by the feature
    status: str = ""             # status feature: target status
    dry: bool = False
    kind_hint: str | None = None  # reset: force EXTERNAL / INTERNAL
    text: str = ""               # provision: the cleaned message, parsed for station / permissions


HELP = ("用法：\n"
        "· @我 离职 <手机号> / @我 在职 <手机号>：修改外部员工在职状态\n"
        "· @我 重置 <手机号>：重置密码（可加 内部/外部 指定类型）\n"
        "· @我 帮忙开一个DEN01的虚拟号，功能需要站点签入、签到签退…：新增临时工并分配站点PDA权限\n"
        "加上 dry / 试运行 只预览不修改。")


def route(text: str) -> Route | None:
    t = strip_mentions(text)
    reset = "重置" in t
    left = "离职" in t
    active = any(k in t for k in ("在职", "复职", "恢复"))
    dry = "试运行" in t or bool(re.search(r"\bdry\b", t, re.I))
    phone = extract_phone_digits(text)
    if is_provision_request(t) and not (reset or left or active):
        return Route(PROVISION, phone, dry=dry, text=t)
    if reset and not (left or active):
        hint = INTERNAL if "内部" in t else EXTERNAL if "外部" in t else None
        return Route(RESET, phone, dry=dry, kind_hint=hint)
    if not reset and left != active:
        return Route(STATUS, phone, status=LEFT if left else ACTIVE, dry=dry)
    return None
