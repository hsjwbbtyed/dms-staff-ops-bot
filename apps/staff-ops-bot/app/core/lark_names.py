"""People written as "@Yuna Liu(Yun Liu)" (a name, not a real Lark mention: that is how the text arrives through a relay) ->
their Lark employee number, by looking the name up in the company directory.

The directory is a list of {"open_id", "name", "en_name", "nickname", "employee_no"}. A name matches when it equals
(case, spaces and punctuation ignored) the person's name, English name, nickname, or "<one>(<other>)" of those, which is how
Lark shows people in a chat. More than one person with the same name = ambiguous = skipped, never guessed."""
from __future__ import annotations

import re
from itertools import permutations

from .textkey import norm_key

_EMP = re.compile(r"[A-Za-z]{0,3}\d{4,9}")


def _keys(u: dict) -> set[str]:
    parts = [str(u.get(f) or "").strip() for f in ("name", "en_name", "nickname")]
    parts = list(dict.fromkeys(p for p in parts if p))
    keys = {norm_key(p) for p in parts}
    for a, b in permutations(parts, 2):
        keys.add(norm_key(f"{a}({b})"))
    return {k for k in keys if len(k) >= 2}


def build_index(directory: list[dict]) -> dict[str, list[dict]]:
    index: dict[str, list[dict]] = {}
    for u in directory:
        for k in _keys(u):
            index.setdefault(k, []).append(u)
    return index


def resolve_at_names(text: str, directory: list[dict]) -> tuple[str, list[tuple[str, str]], list[str]]:
    """-> (text with each recognised "@name" replaced by the person's employee number, [(typed, employee_no)], problems).
    Real mentions ("@_user_1") are left alone. An "@word" that is no one in the directory is dropped from the text and reported."""
    if "@" not in text:
        return text, [], []
    index = build_index(directory)
    out, found, problems = [], [], []
    pos = 0
    for m in re.finditer(r"@(?!_user_\d)", text):
        if m.start() < pos:
            continue
        seg_end = text.find("@", m.end())
        seg_end = len(text) if seg_end < 0 else seg_end
        seg = text[m.end():seg_end]
        hit, used = None, 0
        for end in range(len(seg), 1, -1):                       # the longest piece of what follows that is somebody's name
            cand = seg[:end].strip()
            if len(norm_key(cand)) < 2:
                continue
            people = index.get(norm_key(cand))
            if people:
                hit, used = (cand, people), end
                break
        out.append(text[pos:m.start()])
        if not hit:
            word = seg.split()[0] if seg.split() else ""
            if word:
                problems.append(f"「@{word}」在 Lark 通讯录里没找到这个人")
            out.append(" ")
            pos = m.end() + len(word) if word else m.end()
            continue
        cand, people = hit
        pos = m.end() + used
        emps = {str(u.get("employee_no") or "").strip().upper() for u in people}
        if len(people) > 1 and len(emps) > 1:
            problems.append(f"「{cand}」在通讯录里有 {len(people)} 个同名的人，请改用工号或手机号")
            out.append(" ")
        elif not any(_EMP.fullmatch(e) for e in emps):
            problems.append(f"「{cand}」在通讯录里找到了，但没有读到工号（Lark 资料里没填，或机器人没有读取工号的权限）")
            out.append(" ")
        else:
            emp = next(e for e in emps if _EMP.fullmatch(e))
            found.append((cand, emp))
            out.append(f" {emp} ")
    out.append(text[pos:])
    return "".join(out), found, problems
