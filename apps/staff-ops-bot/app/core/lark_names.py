"""People written as "@Shane Hu(Yuxuan Hu)" (a name, not a real Lark mention: that is how the text arrives through a relay) ->
their Lark employee number.

"Shane Hu(Yuxuan Hu)" is ONE person (the English name and the name in brackets belong together). The company mailbox is
first.last, so the people are looked up by email in one call (Lark: user id by email), their profile is read, and the person
is used only when the typed name really is his name / English name / nickname (or "<one>(<other>)"): a mailbox that merely
looks alike is never enough. Two people for one name = ambiguous = skipped."""
from __future__ import annotations

import re
from itertools import permutations
from typing import Callable

from .textkey import norm_key

_EMP = re.compile(r"[A-Za-z]{0,3}\d{4,9}")
_WITH_ALIAS = re.compile(r"@(?!_user_\d)\s*([A-Za-z][A-Za-z .'\-]*?)\s*[(（]([^()（）]*)[)）]")
_PLAIN = re.compile(r"@(?!_user_\d)\s*([A-Za-z][A-Za-z'\-]*(?:\s+[A-Za-z][A-Za-z'\-]*)?)")
_ANY = re.compile(r"@(?!_user_\d)\s*(\S+)")


def _keys(u: dict) -> set[str]:
    parts = [str(u.get(f) or "").strip() for f in ("name", "en_name", "nickname")]
    parts = list(dict.fromkeys(p for p in parts if p))
    keys = {norm_key(p) for p in parts}
    for a, b in permutations(parts, 2):
        keys.add(norm_key(f"{a}({b})"))
    return {k for k in keys if len(k) >= 2}


def _spans(text: str) -> list[tuple[int, int, str]]:
    """[(start, end, typed name)] of every "@name" that is not a real mention; "@A B(C D)" is one span."""
    out: list[tuple[int, int, str]] = []
    taken: list[tuple[int, int]] = []

    def free(a: int, b: int) -> bool:
        return all(b <= x or a >= y for x, y in taken)
    for rx, build in ((_WITH_ALIAS, lambda m: f"{m.group(1).strip()}({m.group(2).strip()})"),
                      (_PLAIN, lambda m: m.group(1).strip()),
                      (_ANY, lambda m: m.group(1).strip())):
        for m in rx.finditer(text):
            if free(m.start(), m.end()):
                taken.append((m.start(), m.end()))
                out.append((m.start(), m.end(), build(m)))
    return sorted(out)


def resolve_at_names(text: str, find: Callable[[list[str]], dict[str, list[dict]]]
                     ) -> tuple[str, list[tuple[str, str]], list[str]]:
    """-> (text with each recognised "@name" replaced by the person's employee number, [(typed, employee_no)], problems).
    `find(typed names)` -> {typed: [Lark users with name / en_name / nickname / employee_no]}. Real mentions are left alone."""
    spans = _spans(text)
    if not spans:
        return text, [], []
    typed = list(dict.fromkeys(t for _a, _b, t in spans))
    try:
        found = find(typed) or {}
    except Exception:  # noqa: BLE001
        found = {}
    out, got, problems = [], [], []
    pos = 0
    for a, b, t in spans:
        out.append(text[pos:a])
        pos = b
        want = norm_key(t)
        parts = [norm_key(p) for p in re.split(r"[()（）]", t) if p.strip()]
        # the person behind the mailbox must carry at least one of the typed names (exactly) as his name / English name / nickname:
        # the English name may be empty or unreadable for the app, and the other name still proves it
        people = [u for u in found.get(t, []) if want in _keys(u) or any(p in _keys(u) for p in parts if len(p) >= 2)]
        emps = {str(u.get("employee_no") or "").strip().upper() for u in people}
        if not people:
            problems.append(f"「@{t}」在 Lark 里没找到这个人（按邮箱 {t.split('(')[0].strip().lower().replace(' ', '.')}@… 找的；中文名或邮箱不是「名.姓」的请直接写工号）")
            out.append(" ")
        elif len(people) > 1 and len(emps) > 1:
            problems.append(f"「@{t}」匹配到 {len(people)} 个人，请改用工号或手机号")
            out.append(" ")
        elif not any(_EMP.fullmatch(e) for e in emps):
            problems.append(f"「@{t}」找到了，但没有读到工号（Lark 资料里没填，或机器人没有读取工号的权限）")
            out.append(" ")
        else:
            emp = next(e for e in emps if _EMP.fullmatch(e))
            got.append((t, emp))
            out.append(f" {emp} ")
    out.append(text[pos:])
    return "".join(out), got, problems
