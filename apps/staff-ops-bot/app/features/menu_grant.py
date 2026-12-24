"""Feature: add one menu permission (菜单分配) to every single-site temp worker of a site.

Command: `加权限 <站点> <菜单系统> <菜单名或路径>`, e.g. `加权限 DFW01 站点PDA 站点签入`.
  site     = 所属组织 name (DFW01 -> groupId 14), looked up in DMS, exact, case-insensitive.
  system   = 菜单系统 label (站点PDA, Sort-PDA, ...).
  menu     = menu name in that system's tree; `入库/站点签入` disambiguates names that occur twice.
Targets: internal staff with userMold == 临时工, active, whose 所属组织 is ONLY that site. Temp workers that also
belong to other sites are listed for a human, never touched. Permissions are APPENDED (userBindMenu), the
chosen node + its sub-menus + its ancestors, exactly what ticking the node in the DMS tree sends.
Or, instead of a site, a list of phone numbers: `加权限 <菜单系统> <菜单名> <手机号> <手机号>…` -> exactly those
internal staff (active, phone verified against the detail record; temp worker or not, the card shows which).
Two steps like reset: prepare() -> confirm card -> execute() (re-reads everything, so the card may be stale).
"""
from __future__ import annotations

import contextlib
import dataclasses
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from ..core.audit import Audit
from ..core.parallel import WRITE_WORKERS, run_all
from ..core.textkey import norm_key
from ..core.card import with_cancel
from ..core.dms import (ACTIVE, DmsAuthError, digits, DmsClient, DmsError, DmsRateLimited, Group, TempWorker,
                        same_phone)
from ..core.security import validate_phone
from ..core.outcome import CONFIRM, DONE, DRY, ESCALATE, INVALID, NOOP, NOTFOUND, TOKEN_HELP, Ctx, Outcome

log = logging.getLogger(__name__)
FEATURE = "menu_grant"
REMOVE_FEATURE = "menu_remove"
MAX_PHONES = 50             # phone-list mode: at most this many numbers per command
MAX_TARGETS = 200            # refuse bigger batches: probably the wrong site
MAX_CONSECUTIVE_FAILS = 5    # stop hammering DMS when it keeps failing
SHOW = 20                    # people listed in a message
SHOW_MENUS_FOR = 5           # up to this many people get their full menu list in the result
MAX_NAMES = 40               # menu names listed per person

REMOVE_USAGE = ("格式：减权限 <手机号或工号…> <菜单名>，如：减权限 7725550001 路区集包（也可写 remove / revoke / 删权限 / 取消权限）。"
                "只会去掉这一个菜单和它的下级（上级菜单若因此空了也一并去掉），其他权限原样保留；减权限必须写明手机号或工号，不支持按站点批量。")
USAGE = ("格式：加权限 <手机号或工号…> <菜单名>，如：加权限 7725550001 路区集包。菜单名说个大概就行，机器人会翻遍所有菜单系统的整棵树去找，"
         "不用写菜单系统（站点PDA 等）、也不用写站点，菜单权限是全局生效的。想给某个站点所有单站点临时工一起开：加权限 <站点> <菜单名>")
TREE_TTL_S = 600                                   # every system's menu tree, kept for name look-ups without a system
_JOB = re.compile(r"gl\d{4,9}|\d{6}", re.I)        # an employee number as typed: 700001 / GL700001


def _norm(s: str) -> str:
    return norm_key(s)


@dataclass(frozen=True)
class Target:
    group: Group | None                     # None when targets were given as phone numbers
    system_type: int
    system_label: str
    menu_id: int
    menu_path: str                          # 入库/站点签入
    entries: tuple[tuple[int, int | None], ...]   # (menuId, parentNode) as userBindMenu wants them


@dataclass(frozen=True)
class GrantOutcome(Outcome):
    """The result of a batch run; `card` is the same information as a card (the text stays as the fallback)."""
    card: dict | None = None


@dataclass(frozen=True)
class ChoiceOutcome(Outcome):
    """Several menus fit the words: `options` = ((system_key, system_label, "分拣/路区集包", menu_id), ...). Nothing is
    granted; the bot shows a card with one button per option (at most MAX_CHOICES), the text is the fallback."""
    options: tuple = ()
    site: str = ""           # the site words of a batch-by-site request ("" when phone numbers were given)
    remove: bool = False     # the request was 减权限


MAX_CHOICES = 10


@dataclass(frozen=True)
class Plan:
    target: Target
    single: tuple[TempWorker, ...]          # will get the permission
    multi: tuple[TempWorker, ...]           # also in other sites: listed only
    left: int                               # inactive (离职) temp workers, skipped
    problems: tuple[str, ...] = ()          # phone mode: numbers that could not be used, with the reason
    held: frozenset = frozenset()           # user_id_str of people who already have the menu (shown on the confirm card)


def _walk(nodes: list[dict], path: tuple[str, ...] = (), ancestors: tuple[int, ...] = ()):
    for n in nodes or []:
        p = path + (str(n.get("menuName") or ""),)
        yield n, p, ancestors
        yield from _walk(n.get("children") or [], p, ancestors + (int(n["menuId"]),))


def _covers(prefix: str, segs: list[str]) -> bool:
    """`prefix` is spelled by consecutive pieces, each a substring of a LATER segment than the one before."""
    if not prefix:
        return True
    for j, seg in enumerate(segs):
        for m in range(len(prefix), 0, -1):
            if prefix[:m] in seg and _covers(prefix[m:], segs[j + 1:]):
                return True
    return False


def _fuzzy_score(query: str, path: tuple[str, ...]) -> int | None:
    """Does the typed text spell this menu without naming every level? "问题件导出" -> 服务质量/问题件管理/问题件工作台/导出:
    the text splits into pieces that are parts of the names along the path, in order, the last piece in the menu's own
    name. None = no; 2 = the last piece is the whole name of the menu, 1 = only part of it."""
    segs = [_norm(x) for x in path]
    q = _norm(query)
    if len(q) < 2 or not segs:
        return None
    best = None
    for k in range(len(q)):
        tail = q[k:]
        if tail in segs[-1] and _covers(q[:k], segs[:-1]):
            sc = 2 if tail == segs[-1] else 1
            best = sc if best is None or sc > best else best
    return best


def _fuzzy_pick(scored: list) -> list:
    """Keep the best-scored candidates (hits with a whole-name last piece beat partial ones)."""
    if not scored:
        return []
    top = max(sc for sc, _ in scored)
    return [h for sc, h in scored if sc == top]


def _entries(node: dict, ancestors: tuple[int, ...]) -> tuple[tuple[int, int | None], ...]:
    """Node + all its descendants (parent = real parent), then its ancestors, nearest first."""
    out: list[tuple[int, int | None]] = []

    def sub(n: dict, parent: int | None) -> None:
        out.append((int(n["menuId"]), parent))
        for c in n.get("children") or []:
            sub(c, int(n["menuId"]))

    sub(node, ancestors[-1] if ancestors else None)
    for i in range(len(ancestors) - 1, -1, -1):
        out.append((ancestors[i], ancestors[i - 1] if i > 0 else None))
    return tuple(out)


def _split(t: Target) -> tuple[set[int], list[int]]:
    """(the chosen node and all its sub-menus, its ancestors nearest first), from the entries userBindMenu wants."""
    sub = {t.menu_id}
    grew = True
    while grew:
        grew = False
        for m, parent in t.entries:
            if parent in sub and m not in sub:
                sub.add(m)
                grew = True
    return sub, [m for m, _ in t.entries if m not in sub]


def _label(t: Target) -> str:
    return " · ".join(([t.group.name] if t.group else []) + [t.system_label, t.menu_path])


def _people(ws: tuple[TempWorker, ...], held: frozenset = frozenset(), remove: bool = False) -> str:
    def row(w: TempWorker) -> str:
        who = (f"工号 {w.job_number}（编号 {w.user_no}）" if w.job_number and w.job_number != w.user_no else
               f"工号 {w.job_number}" if w.job_number else f"{w.user_no}") + f" {w.name or w.name_masked}"
        if w.phone:                                   # full phone; say who it is, incl. 正式/临时
            who += f" {w.phone} {'临时工' if w.mold == '1' else '非临时工'}"
        mark = ""
        if held:
            has = w.user_id_str in held
            mark = (" ✅已有该菜单" if has else " ➖没有该菜单，会跳过") if remove else (" ✅已有该菜单，会跳过" if has else "")
        return f"· {who}（{'、'.join(w.groups)}）{mark}"
    rows = [row(w) for w in ws[:SHOW]]
    if len(ws) > SHOW:
        rows.append(f"…等共 {len(ws)} 人")
    return "\n".join(rows)


MAX_MENUS = 8


class MenuGrantService:
    def __init__(self, dms: DmsClient, audit: Audit, dry_run: bool):
        self.dms, self.audit, self.dry_run = dms, audit, dry_run
        self._tl = threading.local()
        self.run_info: dict[str, dict] = {}        # card message id -> what execute() really changed (for 撤回加权限)

    def _base(self, ctx: Ctx, dry: bool, remove: bool = False, **kw) -> dict:
        return dict(feature=REMOVE_FEATURE if remove else FEATURE, requester=ctx.requester, chat_id=ctx.chat_id, message_id=ctx.message_id,
                    target_kind="internal", dry_run=dry, **kw)

    # ------------------------------------------------------------------ resolving names
    def _find_group(self, site: str) -> tuple[Group | None, Outcome | None]:
        groups = self.dms.list_groups()
        hit = [g for g in groups if _norm(g.name) == _norm(site)]
        if hit:
            return hit[0], None
        near = [g.name for g in groups if _norm(site) in _norm(g.name)][:8]
        hint = f" 相近的有：{'、'.join(near)}。" if near else ""
        return None, Outcome(NOTFOUND, f"找不到站点（所属组织）「{site}」，请核对名称，如 DFW01。{hint}")

    # ------------------------------------------------------------------ a menu named without its system
    def _all_menus(self) -> list:
        cached = getattr(self, "_menus", None)
        if cached and time.time() - cached[0] < TREE_TTL_S:
            return cached[1]
        items = []
        for key, label in self.dms.menu_systems():
            for node, path, anc in _walk(self.dms.menu_tree(key)):
                items.append(((key, label), node, path, anc))
        self._menus = (time.time(), items)
        return items

    def _hits_anywhere(self, text: str, exact_only: bool = False) -> list:
        """Menus in ANY system whose name (or trailing path) is `text`; failing that, whose name contains it."""
        segs = [_norm(x) for x in re.split(r"[/>＞]", text) if x.strip()]
        if not segs:
            return []
        items = self._all_menus()
        exact = [h for h in items if [_norm(x) for x in h[2][-len(segs):]] == segs]
        if exact or exact_only:
            return exact
        return _fuzzy_pick([(sc, h) for h in items if (sc := _fuzzy_score("".join(segs), h[2])) is not None])

    def _loose_hits(self, text: str, limit: int = 8) -> list:
        """No menu is spelled like `text`: the menus of ALL systems whose path shares most of its character pairs (批量集包 ->
        集包批量导入, 集包签入 …), best first. Only offered to tap, never picked."""
        q = _norm(re.sub(r"[/>＞]", "", text))
        if len(q) < 3:
            return []
        grams = {q[i:i + 2] for i in range(len(q) - 1)}
        scored = []
        for h in self._all_menus():
            hay = _norm("".join(h[2]))
            sc = sum(1 for g in grams if g in hay) / len(grams)
            if sc >= 0.5:
                scored.append((sc, -len(hay), h))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return [h for _, _, h in scored[:limit]]

    def menu_known(self, text: str, exact_only: bool = False) -> bool:
        try:
            return bool(self._hits_anywhere(text, exact_only))
        except Exception:  # noqa: BLE001 - a hiccup while reading the trees: "not a menu", the caller keeps its own route
            log.exception("could not search the menu trees")
            return False

    MAX_NAME_TRIES = 40

    def names_to_jobs(self, words: tuple[str, ...]) -> tuple[list[tuple[str, str]], list[str]]:
        """People typed by name among the leftover words of a grant ("加权限 张三 李四 John Smith 司机画像"). A word (or a run of 2-3
        words, longest first, for "John Smith") that is not a menu / organisation is looked up in 内部员工 by name; it counts only
        when the FULL name matches exactly (case and spacing ignored) and exactly one person has it.
        -> ([(typed text, employee number)], problems like "重名")."""
        out: list[tuple[str, str]] = []
        problems: list[str] = []
        ws = [w for w in words if w not in self._MENU_FILLER]
        i, tries = 0, 0
        while i < len(ws):
            hit = None
            for size in (3, 2, 1):
                if i + size > len(ws) or tries >= self.MAX_NAME_TRIES:
                    continue
                cand = " ".join(ws[i:i + size])
                if len(cand) < 2 or self.menu_known(cand) or self.names_org(cand) or self.names_menu_system(cand):
                    continue
                tries += 1
                want = " ".join(cand.split()).casefold()
                same = []
                for st in self.dms.search_internal_by_name(cand):
                    d = self.dms.get_detail(st.user_id_str)
                    if " ".join(str(d.get("userName") or "").split()).casefold() == want:
                        same.append(st)
                if len(same) == 1:
                    st = same[0]
                    hit = (size, cand, st.job_number or ("GL" + st.user_no))
                    break
                if len(same) > 1:
                    problems.append(f"「{cand}」有 {len(same)} 个同名的内部员工，机器人不替你选，请改用工号或手机号。")
                    hit = (size, cand, "")
                    break
            if hit:
                if hit[2]:
                    out.append((hit[1], hit[2]))
                i += hit[0]
            else:
                i += 1
        return out, problems

    def names_org(self, text: str) -> bool:
        names = {_norm(g.name) for g in self.dms.list_groups()}
        return any(_norm(w) in names for w in text.split())

    def names_menu_system(self, rest: str, fuzzy: bool = False) -> bool:
        """True if some run of consecutive words in `rest` spells a menu system (站点PDA, Hub PDA, ...), anywhere.
        fuzzy=True (加权限 only): a part of a system's name that fits exactly one system also counts (hub, 站点, dsp)."""
        words = rest.split()
        if fuzzy:
            return self._system_in(words) is not None
        labels = {_norm(label) for _, label in self.dms.menu_systems()}
        return any(_norm(" ".join(words[i:j])) in labels
                   for i in range(len(words)) for j in range(i + 1, len(words) + 1))

    def menu_found_with_system_hint(self, rest: str) -> bool:
        """A piece of a system's name (hub, 站点) only counts when the menu is really found inside that system; otherwise
        the word was something else (a post called DSP ...). Never raises: a hiccup means "no"."""
        try:
            hit = self._system_in(rest.split())
            if not hit:
                return False
            menu, bad = self._find_menu(hit[0], " ".join(hit[1]))
            return bad is None or bad.kind != NOTFOUND
        except Exception:  # noqa: BLE001
            log.exception("could not check the system hint")
            return False

    def _system_in(self, words: list[str]) -> tuple[tuple[int, str], list[str]] | None:
        """The menu system named somewhere in `words` -> (system, the other words). A run of words that spells a system
        (Hub PDA) or is a piece of the name of exactly ONE system (hub, 站点, dsp) names it; the longest run wins.
        Something must be left over for the menu name, unless the run spells the system in full."""
        labels = [(k, lb, _norm(lb)) for k, lb in self.dms.menu_systems()]
        n = len(words)
        for size in range(n, 0, -1):
            for i in range(0, n - size + 1):
                q = _norm(" ".join(words[i:i + size]))
                if not q:
                    continue
                exact = [(k, lb) for k, lb, nl in labels if nl == q]
                cand = exact or ([(k, lb) for k, lb, nl in labels if q in nl] if len(q) >= 2 else [])
                if len(cand) == 1 and (exact or size < n):
                    return cand[0], words[:i] + words[i + size:]
        return None

    def _order_words(self, words: list[str], phones: tuple[str, ...]) -> tuple[str, str]:
        """Site, system and menu words in any order -> (site, "<system> <menu>") as prepare() wants them.
        The site is the word that names an organisation; the system is a run of words that spells a menu system
        (it may contain a space: Hub PDA); whatever is left, in the order written, is the menu."""
        words = list(words)
        site = ""
        if phones:                                # each person already has his own 所属组织 and menus are global: a site word is noise
            names = {_norm(g.name) for g in self.dms.list_groups()}
            words = [w for w in words if _norm(w) not in names] or words
        if not phones:
            names = {_norm(g.name) for g in self.dms.list_groups()}
            idx = next((i for i, w in enumerate(words) if _norm(w) in names), None)
            if idx is None:                       # no organisation by that name: first word, so the not-found hint shows
                site, words = (words[0], words[1:]) if words else ("", [])
            else:
                site = words[idx]
                del words[idx]
        labels = {_norm(label) for _, label in self.dms.menu_systems()}
        best = None                               # (start, end) of the longest run that spells a system
        for i in range(len(words)):
            for j in range(len(words), i, -1):
                if _norm(" ".join(words[i:j])) in labels and (best is None or j - i > best[1] - best[0]):
                    best = (i, j)
                    break
        if best:
            i, j = best
            words = words[i:j] + words[:i] + words[j:]
        return site, " ".join(words)

    def prepare_words(self, words: tuple[str, ...], ctx: Ctx, dry: bool = False,
                      phones: tuple[str, ...] = (), remove: bool = False) -> tuple[Outcome, Plan | None]:
        try:
            site, rest = self._order_words(list(words), phones)
        except DmsError:                          # DMS hiccup while sorting: fall back to the written order
            site, rest = ("", " ".join(words)) if phones else ((words[0] if words else ""), " ".join(words[1:]))
        return self.prepare(site, rest, ctx, dry, phones, remove=remove)

    def _find_system(self, rest: str) -> tuple[tuple[int, str] | None, str, Outcome | None]:
        """The menu system named anywhere in `rest` (exact, or a piece of one system's name) -> (system, remaining text)."""
        hit = self._system_in(rest.split())
        if hit:
            return hit[0], " ".join(hit[1]), None
        names = "、".join(label for _, label in self.dms.menu_systems())
        return None, "", Outcome(INVALID, f"没有识别到菜单系统。可选：{names}。")

    def _find_menu(self, system: tuple[int, str], menu_text: str) -> tuple[dict | None, Outcome | None]:
        tree = self.dms.menu_tree(system[0])
        segs = [_norm(s) for s in re.split(r"[/>＞]", menu_text) if s.strip()]
        if not segs:
            return None, Outcome(INVALID, f"请写菜单名。{USAGE}")
        hits = []
        for node, path, anc in _walk(tree):
            if [_norm(x) for x in path[-len(segs):]] == segs:
                hits.append((node, path, anc))
        if not hits:                                       # not spelled level by level: look through the whole tree
            hits = _fuzzy_pick([(sc, (n, p, a)) for n, p, a in _walk(tree)
                                if (sc := _fuzzy_score("".join(segs), p)) is not None])
        if not hits:
            near = [("/".join(p)) for n, p, _ in _walk(tree) if segs[-1] in _norm(p[-1])][:8]
            hint = f" 相近的有：{'、'.join(near)}。" if near else ""
            return None, Outcome(NOTFOUND, f"在「{system[1]}」里找不到菜单「{menu_text}」。{hint}")
        if len(hits) > 1:
            paths = "\n".join(f"· {'/'.join(p)}" for _, p, _ in hits[:10])
            more = f"\n…等共 {len(hits)} 处" if len(hits) > 10 else ""
            opt = tuple((system[0], system[1], "/".join(p), int(n["menuId"])) for n, p, _ in hits[:MAX_CHOICES]) \
                if len(hits) <= MAX_CHOICES else ()
            return None, ChoiceOutcome(INVALID, f"「{menu_text}」在「{system[1]}」里匹配到 {len(hits)} 处，没有授权。请再写具体一点（可写上一级的名字）：\n{paths}{more}", options=opt)
        node, path, anc = hits[0]
        return {"node": node, "path": "/".join(path), "anc": anc}, None

    def _target(self, group: Group, system: tuple[int, str], menu: dict) -> Target:
        return Target(group, system[0], system[1], int(menu["node"]["menuId"]), menu["path"],
                      _entries(menu["node"], menu["anc"]))

    def _classify(self, target: Target) -> Plan:
        ws = self.dms.search_temp_workers(target.group.group_id)
        active = [w for w in ws if w.status == ACTIVE]
        want = _norm(target.group.name)
        single = tuple(w for w in active if len(w.groups) == 1 and _norm(w.groups[0]) == want)
        multi = tuple(w for w in active if w not in single)
        # the lists in cards/results show real names and phones: look up the ones that will be displayed
        return Plan(target, self._reveal(single), self._reveal(multi), len(ws) - len(active))

    def _reveal(self, ws: tuple[TempWorker, ...]) -> tuple[TempWorker, ...]:
        return tuple(self.dms.reveal_worker(w) if i < SHOW else w for i, w in enumerate(ws))

    def _by_job(self, raw: str) -> list:
        """An employee number: 员工工号 with and without the GL prefix, then the employee number (userNo). Exact."""
        bare = raw[2:] if raw.upper().startswith("GL") else raw
        for fn, arg in ((self.dms.search_internal_by_job_number, "GL" + bare), (self.dms.search_internal_by_job_number, bare),
                        (self.dms.search_internal_by_user_no, bare)):
            found = fn(arg)
            if found:
                return found
        return []

    def _classify_phones(self, target: Target, phones: tuple[str, ...]) -> Plan:
        """Look every number up among internal staff. Only a unique, active, phone-verified match is a target."""
        cache = getattr(self._tl, "people", None)                 # several menus in one request: look the people up once
        if cache is not None:
            hit = cache.get(phones)
            if hit is None:
                hit = cache[phones] = self._classify_phones_raw(target, phones)
            return dataclasses.replace(hit, target=target)
        return self._classify_phones_raw(target, phones)

    CLASSIFY_WORKERS = 6

    def _classify_phones_raw(self, target: Target, phones: tuple[str, ...]) -> Plan:
        """Each number is looked up on its own (4 at a time: the DMS round trips are the slow part), then the answers are merged
        in the order typed, so "same person twice" and the order of the card never depend on which lookup finished first."""
        if len(phones) > 1:
            with ThreadPoolExecutor(max_workers=self.CLASSIFY_WORKERS) as ex:
                results = list(ex.map(self._classify_one, phones))
        else:
            results = [self._classify_one(raw) for raw in phones]
        ok: list[TempWorker] = []
        problems: list[str] = []
        for worker, msg in results:
            if worker is None:
                problems.append(msg)
            elif any(w.user_id_str == worker.user_id_str for w in ok):
                problems.append(f"{msg}：与前面的号码是同一个人，已合并")
            else:
                ok.append(worker)
        return Plan(target, tuple(ok), (), 0, tuple(problems))

    @staticmethod
    def _masked_fits(masked: str, phone: str) -> bool | None:
        """Does the search list's masked phone ("772***0001") fit the number typed? None = it cannot tell (no usable mask)."""
        m = (masked or "").strip()
        if "*" not in m:
            return same_phone(m, phone) if digits(m) else None
        head, tail = digits(m.split("*", 1)[0]), digits(m.rsplit("*", 1)[1])
        d = digits(phone)
        d = d[1:] if len(d) == 11 and d.startswith("1") and not (d.startswith(head) and d.endswith(tail)) else d
        return bool(head or tail) and d.startswith(head) and d.endswith(tail)

    def _classify_one(self, raw: str) -> tuple[TempWorker | None, str]:
        """One typed number -> (the person, its tag) or (None, why not): ONE search in DMS and nothing else. The search list already
        says who and whether he is active, so no detail is read. An employee number matches exactly; a phone number is checked
        against the masked phone in the list (the detail is read only when the list gives no usable mask). Whether he already
        has the menu is found out at write time, which skips him."""
        job = bool(_JOB.fullmatch(raw))
        dg = digits(raw)
        phone = ""
        if not job:
            phone, _err = validate_phone(raw)                   # no length rule: whatever digits were typed are looked up
        if not (job or phone):
            return None, f"{raw}：没有识别到号码"
        tag = raw.upper() if job else phone
        try:
            found, via = [], ""
            # an employee number first when it looks like one, a phone number first otherwise; the second way is only a fallback
            steps = ([("job", raw)] + ([("phone", dg)] if len(dg) >= 7 else [])) if job else \
                    ([("phone", phone)] if len(dg) >= 7 else []) + [("job", dg)]
            for how, val in steps:
                found = self._by_job(val) if how == "job" else self.dms.search_internal_by_phone(val)
                if found:
                    via = how
                    break
            if not found:
                return None, f"{tag}：内部员工里查不到（手机号、员工工号都试过）"
            if len(found) > 1:
                return None, f"{tag}：匹配到 {len(found)} 个员工，请人工处理"
            st = found[0]
            who_phone = ""
            if via == "phone":
                fits = self._masked_fits(st.phone_masked, phone)
                if fits is None:                                # no usable mask in the list: read the detail once
                    if not same_phone(self.dms.get_detail(st.user_id_str).get("phoneNumber", ""), phone):
                        return None, f"{tag}：详情里的手机号与查询不一致，请人工处理"
                elif not fits:
                    return None, f"{tag}：搜到的人手机号对不上（可能是号码相近的另一个人），请人工处理"
                who_phone = phone
        except DmsAuthError:
            raise
        except DmsError as e:                      # one bad lookup must not sink the rest
            return None, f"{tag}：查询失败（{str(e)[:40]}）"
        if str(st.status) != ACTIVE:
            return None, f"{tag}：已离职，未处理"
        if not st.user_id:
            return None, f"{tag}：取不到用户 ID，请人工处理"
        w = TempWorker(
            user_id=st.user_id, user_id_str=st.user_id_str, user_no=st.user_no,
            name_masked=st.name_masked, name="", status=ACTIVE,
            groups=tuple(x.strip() for x in st.group_names.split(",") if x.strip()),
            phone=who_phone, mold=st.mold or "", job_number=st.job_number or "")
        return self.dms.reveal_worker(w), tag             # the cards show the real name and phone (read now, with the others in parallel)

    def _resolve_menu(self, rest: str, base: dict) -> tuple[tuple[tuple[int, str], dict] | None, Outcome | None]:
        system, menu_text, bad = self._find_system(rest)
        if bad:                                   # no system named: find the menu in every system
            hits = self._hits_anywhere(rest)
            if not hits:
                self.audit.log(event="not_found", detail=f"menu={rest}", **base)
                near = self._loose_hits(rest)
                if near:                          # nothing spelled like that anywhere: the closest menus of the whole tree, to tap
                    opts = "\n".join(f"· {h[0][1]} / {'/'.join(h[2])}" for h in near)
                    opt = tuple((h[0][0], h[0][1], "/".join(h[2]), int(h[1]["menuId"])) for h in near)
                    return None, ChoiceOutcome(INVALID, f"整棵菜单树里没有叫「{rest}」的菜单，没有授权。最接近的有：\n{opts}", options=opt)
                return None, Outcome(INVALID, f"所有菜单系统里都找不到和「{rest}」相近的菜单，没有授权。请核对菜单名，或写上菜单系统名和上一级的名字。")
            if len(hits) > 1:                     # several: never guess; ONE fuzzy hit goes to the card, which shows its full path
                opts = "\n".join(f"· {h[0][1]} / {'/'.join(h[2])}" for h in hits[:10])
                more = f"\n…等共 {len(hits)} 个" if len(hits) > 10 else ""
                opt = tuple((h[0][0], h[0][1], "/".join(h[2]), int(h[1]["menuId"])) for h in hits[:MAX_CHOICES]) \
                    if len(hits) <= MAX_CHOICES else ()
                return None, ChoiceOutcome(INVALID, f"「{rest}」匹配到 {len(hits)} 个菜单，没有授权。请写完整的菜单名或路径：\n{opts}{more}", options=opt)
            system, node, path, anc = hits[0]
            return (system, {"node": node, "path": "/".join(path), "anc": anc}), None
        menu, bad = self._find_menu(system, menu_text)
        if bad and bad.kind == NOTFOUND:                     # the word taken for a system may have been part of the menu name
            hits = self._hits_anywhere(rest)
            if len(hits) == 1:
                system, node, path, anc = hits[0]
                return (system, {"node": node, "path": "/".join(path), "anc": anc}), None
        if bad:
            self.audit.log(event="not_found", detail=f"menu={menu_text}", **base)
            return None, bad
        return (system, menu), None

    # ------------------------------------------------------------------ step 1
    def _pick(self, system_key: int, menu_id: int, base: dict) -> tuple[tuple[tuple[int, str], dict] | None, Outcome | None]:
        """The menu a person tapped on the choice card, found again by id (the tree may have changed since)."""
        label = next((lb for k, lb in self.dms.menu_systems() if k == system_key), None)
        if label is not None:
            for node, path, anc in _walk(self.dms.menu_tree(system_key)):
                if int(node["menuId"]) == int(menu_id):
                    return ((system_key, label), {"node": node, "path": "/".join(path), "anc": anc}), None
        self.audit.log(event="not_found", detail=f"picked menu {system_key}/{menu_id}", **base)
        return None, Outcome(NOTFOUND, "选的这个菜单已经不存在了，请重新发起。")

    def prepare(self, site: str, rest: str, ctx: Ctx, dry: bool = False,
                phones: tuple[str, ...] = (), picked: tuple[int, int] | None = None,
                remove: bool = False) -> tuple[Outcome, Plan | None]:
        dry = dry or self.dry_run
        base = self._base(ctx, dry, remove)
        usage = REMOVE_USAGE if remove else USAGE
        if (not rest.strip() and not picked) or not (site or phones) or (remove and not phones):
            return Outcome(INVALID, usage), None
        if len(phones) > MAX_PHONES:
            return Outcome(INVALID, f"一次最多 {MAX_PHONES} 个手机号，你给了 {len(phones)} 个，请分批发。"), None
        try:
            group = None
            if not phones:
                group, bad = self._find_group(site)
                if bad:
                    self.audit.log(event="not_found", detail=f"site={site}", **base)
                    return bad, None
            resolved, bad = self._pick(picked[0], picked[1], base) if picked else self._resolve_menu(rest, base)
            if bad:
                if isinstance(bad, ChoiceOutcome):
                    bad = dataclasses.replace(bad, site=site if not phones else "", remove=remove)
                return bad, None
            system, menu = resolved
            target = self._target(group, system, menu)
            plan = self._classify_phones(target, phones) if phones else self._classify(target)
        except DmsAuthError as e:
            return self._auth(e, base), None
        except DmsError as e:
            log.exception("DMS error")
            self.audit.log(event="dms_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e)), None
        t = plan.target
        label = _label(t)
        if len(plan.single) > MAX_TARGETS:
            self.audit.log(event="too_many", detail=f"{label} n={len(plan.single)}", **base)
            return Outcome(INVALID, f"{t.group.name} 有 {len(plan.single)} 个单站点临时工，超过一次最多 {MAX_TARGETS} 人，"
                                    "站点可能写错了，请核对。"), None
        if not plan.single:
            extra = f"\n多站点临时工 {len(plan.multi)} 人（未处理）：\n{_people(plan.multi)}" if plan.multi else ""
            if plan.problems:
                extra += "\n未处理的号码：\n" + "\n".join(f"· {p}" for p in plan.problems)
            why = "没有可处理的手机号" if phones else f"{t.group.name} 没有可处理的单站点在职临时工"
            return Outcome(NOTFOUND, f"{label}：{why}。{extra}"), None
        if len(plan.single) <= SHOW:                         # who already has it: shown on the card, so nobody confirms a no-op
            held = set()
            try:
                for w in plan.single:
                    ids = self.dms.user_menu_ids(w.user_id_str)
                    if ids is not None and (t.menu_id in ids if remove else all(m in ids for m, _ in t.entries)):
                        held.add(w.user_id_str)
                plan = dataclasses.replace(plan, held=frozenset(held) or frozenset({""}))
            except DmsError:                                 # only a nicety: the real work re-reads everything
                pass
        self.audit.log(event="prepared", detail=f"{label} single={len(plan.single)} multi={len(plan.multi)} "
                                                f"problems={len(plan.problems)}", **base)
        return Outcome(CONFIRM, label), plan


    # ------------------------------------------------------------------ several menus for the same people
    _MENU_FILLER = frozenset({"权限", "菜单", "功能", "菜单权限", "的", "和", "及", "与", "以及", "还有"})

    @contextlib.contextmanager
    def people_cache(self):
        """Inside this block the same list of numbers is looked up once, however many menus follow."""
        self._tl.people = {}
        try:
            yield
        finally:
            self._tl.people = None

    def _parent_children(self, names: list[str], hints: list[str]) -> list[str] | None:
        """`袋号查询 导出 日志`: the first word is ONE menu that has sub-menus and every other word names one of them -> those
        sub-menus ("袋号查询/导出", "袋号查询/日志"). None when the words do not read that way."""
        if len(names) < 3:
            return None
        hits = self._hits_anywhere(names[0], exact_only=True)
        if hints:
            want = {_norm(h) for h in hints}
            hits = [h for h in hits if _norm(h[0][1]) in want] or hits
        if len(hits) != 1 or not hits[0][1].get("children"):
            return None
        node, path = hits[0][1], hits[0][2]
        out: list[str] = []
        for t in names[1:]:
            kids = [c for c in node["children"] if _norm(c["menuName"]) == _norm(t)] or \
                   [c for c in node["children"] if _norm(t) in _norm(c["menuName"])]
            if len(kids) != 1:
                return None
            out.append("/".join(path) + "/" + kids[0]["menuName"])
        return out

    def prepare_menus(self, words: tuple[str, ...], phones: tuple[str, ...], ctx: Ctx,
                      dry: bool = False, remove: bool = False) -> tuple[Outcome, list[Plan] | None]:
        """`加菜单权限 <号码> 提单信息维护 中心到件 轨迹查询`: every word is one menu (a menu system named among them is a hint
        for the others). All menus must resolve, otherwise nothing is offered. -> (outcome, one Plan per menu)."""
        toks = [w for w in words if w not in self._MENU_FILLER]
        hints = [w for w in toks if self.names_menu_system(w)]
        names = [w for w in toks if w not in hints]
        hint = " ".join(hints)
        if len(names) < 2 or not phones:
            return Outcome(INVALID, REMOVE_USAGE if remove else USAGE), None
        names = self._parent_children(names, hints) or names
        if len(names) > MAX_MENUS:
            return Outcome(INVALID, f"一次最多 {MAX_MENUS} 个菜单，你给了 {len(names)} 个，请分批发。"), None
        plans: list[Plan] = []
        bad: list[str] = []
        with self.people_cache():
            for n in dict.fromkeys(names):
                out, plan = self.prepare("", f"{hint} {n}".strip(), ctx, dry, phones, remove=remove)
                if out.kind == CONFIRM and plan:
                    plans.append(plan)
                elif isinstance(out, ChoiceOutcome) and out.text.startswith("整棵菜单树里没有叫"):
                    bad.append(out.text.split("，没有授权。", 1)[0] + "（最接近的请单独发一次加权限，点选）")
                elif isinstance(out, ChoiceOutcome):
                    bad.append(f"「{n}」在多个菜单系统里都有，请在它前面写上系统名（如 业务系统 {n}）")
                elif out.kind == ESCALATE:
                    return out, None
                else:
                    bad.append(out.text.splitlines()[0] if out.text else f"「{n}」没有识别")
        if bad:
            return Outcome(NOTFOUND, f"有菜单没有找到，一个都没有{'减' if remove else '授权'}：\n" + "\n".join(f"· {b}" for b in bad)), None
        return Outcome(CONFIRM, " / ".join(_label(p.target) for p in plans)), plans

    def _auth(self, e: Exception, base: dict) -> Outcome:
        self.audit.log(event="auth_error", detail=str(e), **base)
        return Outcome(ESCALATE, "DMS 登录已失效，已通知管理员，请稍后再试。", f"DMS token 失效/无权限：{e}\n{TOKEN_HELP}")

    # ------------------------------------------------------------------ step 2
    def execute(self, group_id: int | None, system_type: int, menu_id: int, dry: bool, ctx: Ctx,
                phones: tuple[str, ...] = (), remove: bool = False, only: dict | None = None,
                expect: int | None = None, progress=None) -> Outcome:
        """only (撤回 of a 加权限): user_id_str -> the menu ids that add really created for that person; with it, remove
        takes away exactly those (never a sub-menu the person had before)."""
        dry = dry or self.dry_run
        if remove and not phones:
            return Outcome(INVALID, REMOVE_USAGE)
        base = self._base(ctx, dry, remove)
        try:
            group = next((g for g in self.dms.list_groups() if g.group_id == group_id), None) if not phones else None
            system = next(((k, v) for k, v in self.dms.menu_systems() if k == system_type), None)
            tree = self.dms.menu_tree(system_type) if system else []
            hit = next(((n, p, a) for n, p, a in _walk(tree) if int(n["menuId"]) == menu_id), None) if system else None
            if not ((group or phones) and system and hit):
                return Outcome(NOTFOUND, "站点或菜单已不存在，请重新发起。")
            target = self._target(group, system, {"node": hit[0], "path": "/".join(hit[1]), "anc": hit[2]})
            plan = self._classify_phones(target, phones) if phones else self._classify(target)
        except DmsAuthError as e:
            return self._auth(e, base)
        except DmsError as e:
            self.audit.log(event="dms_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e))
        t = plan.target
        label = _label(t)
        if expect is not None and len(plan.single) != expect:        # the list changed between the card and the click
            self.audit.log(event="list_changed", detail=f"card showed {expect}, now {len(plan.single)}", **base)
            return Outcome(INVALID, f"名单在你发起之后变了（卡片上是 {expect} 人，现在是 {len(plan.single)} 人），"
                                    "为安全起见没有执行，请重新发起。")
        if len(plan.single) > MAX_TARGETS:
            return Outcome(INVALID, f"单站点临时工 {len(plan.single)} 人，超过一次最多 {MAX_TARGETS} 人，已取消。")
        detail = f"{'REMOVE ' if remove else ''}{t.group.name if t.group else 'phones'}/{t.system_label}/{t.menu_path} ({len(t.entries)} menus)"
        all_drop, all_anc = _split(t)
        done, had, would, failed, abort = [], [], [], [], ""
        added_by: dict[str, list[int]] = {}
        streak = 0
        tick = progress or (lambda *_a: None)
        lock = threading.Lock()
        state = {"streak": 0, "abort": ""}

        def one(w) -> None:
            """One person, a few at a time (each is its own read-then-write, serialised per person in the client). Whatever
            happened is recorded in done / had / would / failed; an auth failure or a run of failures sets `abort`."""
            wb = dict(base, target_user_no=w.user_no, phone=w.phone)
            try:
                have = self.dms.user_menu_ids(w.user_id_str)
                if only is not None:
                    mine = list(only.get(w.user_id_str) or ())      # ancestors it created go only if they are childless now
                    drop, ancestors = {m for m in mine if m in all_drop}, [m for m in mine if m not in all_drop]
                else:
                    drop, ancestors = all_drop, all_anc
                if remove and have is not None and not (drop & have):
                    self.audit.log(event="noop", detail=detail, **wb)
                    with lock:
                        had.append(w)
                    return
                if not remove and have is not None and all(m in have for m, _ in t.entries):
                    self.audit.log(event="noop", detail=detail, **wb)       # already has it: skipped
                    with lock:
                        had.append(w)
                    return
                if dry:
                    self.audit.log(event="dry_run", detail=detail, **wb)
                    with lock:
                        would.append(w)
                    return
                before = f" before={sorted(have)}"[:400] if have is not None else ""       # lets a person restore by hand
                self.audit.log(event="attempt", detail=detail + before, **wb)      # log BEFORE writing
                mine_added: list[int] = []
                if remove:
                    self.dms.unbind_menus(w.user_id, w.user_id_str, drop, ancestors)
                    after = self.dms.user_menu_ids(w.user_id_str)
                    if after is not None and (after & drop or (have is not None and (have - drop - set(ancestors)) - after)):
                        raise DmsError(None, "saved but the menus afterwards are not what was expected")
                else:
                    self.dms.bind_menus(w.user_id, w.user_id_str, t.system_type, list(t.entries))
                    after = self.dms.user_menu_ids(w.user_id_str)
                    if after is not None and not all(m in after for m, _ in t.entries):
                        raise DmsError(None, "saved but menus not visible afterwards")
                    if have is not None and have - after:
                        raise DmsError(None, "saved but some existing menus disappeared")
                    mine_added = [m for m, _ in t.entries if have is None or m not in have]
                self.audit.log(event="ok", detail=detail, **wb)
                with lock:
                    done.append(w)
                    if not remove:
                        added_by[w.user_id_str] = mine_added
                    state["streak"] = 0
            except DmsAuthError as e:
                self._safe_log("auth_error", wb, str(e))
                with lock:
                    state["abort"] = f"DMS 登录失效：{e}\n{TOKEN_HELP}"
            except (DmsError, DmsRateLimited) as e:
                self._safe_log("dms_error", wb, str(e))
                with lock:
                    failed.append((w, str(e)))
                    state["streak"] += 1
                    if state["streak"] >= MAX_CONSECUTIVE_FAILS:
                        state["abort"] = f"连续 {state['streak']} 人失败，已中止：{e}"
            except Exception as e:  # noqa: BLE001 - must reach the owner
                log.exception("unhandled error")
                self._safe_log("error", wb, repr(e))
                with lock:
                    failed.append((w, repr(e)))
                    state["abort"] = f"内部错误：{e!r}"

        run_all(plan.single, one, WRITE_WORKERS, stop=lambda _r: bool(state["abort"]),
                on_done=lambda _n, _res: tick(len(done) + len(had) + len(would), len(failed), len(plan.single), "·"))
        abort = state["abort"]
        rank = {w.user_id_str: i for i, w in enumerate(plan.single)}                # lists in the order typed, not the order finished
        for lst in (done, had, would):
            lst.sort(key=lambda w: rank.get(w.user_id_str, 0))
        failed.sort(key=lambda fw: rank.get(fw[0].user_id_str, 0))
        tick(len(done) + len(had) + len(would), len(failed) + (len(plan.single) - len(done) - len(had) - len(would) - len(failed) if abort else 0), len(plan.single), "")
        if done and not dry and ctx.message_id:
            self.run_info[ctx.message_id] = {"remove": remove, "st": t.system_type, "mid": t.menu_id,
                                             "who": [w.user_no if len(digits(w.user_no)) >= 5 else (w.phone or w.user_no) for w in done],
                                             "added": added_by}
            while len(self.run_info) > 200:                     # never grows: the bot pops what it uses
                self.run_info.pop(next(iter(self.run_info)))
        rows = [] if dry else self._menu_rows(tree, done + had)
        current = self._menus_text(rows, plan.target.system_label, len(done + had))
        out = self._summary(plan, label, dry, done, had, would, failed, abort, base, detail, current, remove)
        try:
            card = _result_card(plan, label, dry, done, had, would, failed, abort, rows, remove, out.kind)
        except Exception:  # noqa: BLE001 - the text version is the fallback
            log.exception("result card failed")
            card = None
        return GrantOutcome(out.kind, out.text, out.owner_note, card)

    def _safe_log(self, event: str, wb: dict, detail: str) -> None:
        try:
            self.audit.log(event=event, detail=detail, **wb)
        except Exception:  # noqa: BLE001
            log.exception("audit also failed")

    def _menu_rows(self, tree: list[dict], workers: list[TempWorker]) -> list[dict]:
        """Each handled person's menus right now: [{who, total, mine (menu paths in the edited system), other, err}].
        Up to SHOW_MENUS_FOR people get the paths, more than that just counts. Never raises."""
        if not workers:
            return []
        names = {int(n["menuId"]): "/".join(p) for n, p, _a in _walk(tree)}
        rows = []
        for w in workers[:SHOW_MENUS_FOR] if len(workers) <= SHOW_MENUS_FOR else workers[:SHOW]:
            try:
                ids = self.dms.user_menu_ids(w.user_id_str)
            except DmsError:
                ids = None
            row = {"who": f"{w.user_no} {w.name or w.name_masked}", "err": ids is None}
            if ids is not None:
                mine = [names[i] for i in sorted(ids) if i in names]
                row.update(total=len(ids), mine=mine, other=len(ids) - len(mine), counts_only=len(workers) > SHOW_MENUS_FOR)
            rows.append(row)
        return rows

    @staticmethod
    def _menus_text(rows: list[dict], system_label: str, n_people: int) -> str:
        if not rows:
            return ""
        lines = []
        for r in rows:
            if r["err"]:
                lines.append(f"· {r['who']}：读取失败，请到 DMS 页面查看")
            elif r["counts_only"]:
                lines.append(f"· {r['who']}：共 {r['total']} 项菜单权限（{system_label} {len(r['mine'])} 项，其他系统 {r['other']} 项）")
            else:
                mine = r["mine"]
                shown = "、".join(mine[:MAX_NAMES]) + (f"…等共 {len(mine)} 项" if len(mine) > MAX_NAMES else "")
                lines.append(f"· {r['who']}：{system_label}（{len(mine)} 项）{shown or '无'}"
                             + (f"；其他系统 {r['other']} 项" if r["other"] else ""))
        head = "\n目前的菜单权限：" if n_people <= SHOW_MENUS_FOR else "\n目前的菜单权限（人数较多，只显示数量）："
        return head + "\n" + "\n".join(lines)

    def _summary(self, plan: Plan, label: str, dry: bool, done, had, would, failed, abort, base, detail,
                 current: str = "", remove: bool = False) -> Outcome:
        todo = len(plan.single) - len(done) - len(had) - len(would) - len(failed)
        lines = [f"{'减权限：' if remove else ''}{label}（{'指定手机号' if plan.target.group is None else '单站点临时工'} {len(plan.single)} 人）"]
        verb = "移除" if remove else "新增"
        skip = "本来就没有该权限" if remove else "本来就有该权限，已跳过"
        if dry:
            parts = [f"[试运行] 将{verb} {len(would)} 人"] + ([f"{len(had)} 人{skip}"] if had else [])
            lines.append("，".join(parts) + "，未写入 DMS。")
        else:
            parts = ([f"已{verb} {len(done)} 人"] if done or not had else []) + ([f"{len(had)} 人{skip}"] if had else []) + \
                    ([f"失败 {len(failed)} 人"] if failed else [])
            lines.append("，".join(parts) + "。")
        if failed:
            lines.append("失败：" + "；".join(f"{w.user_no}（{r[:60]}）" for w, r in failed[:SHOW]))
        if abort and todo:
            lines.append(f"已中止，还有 {todo} 人未处理，请人工检查后重发（已处理的会被跳过）。")
        if plan.multi:
            lines.append(f"\n多站点临时工 {len(plan.multi)} 人，未修改，请人工确认：\n{_people(plan.multi)}")
        if plan.left:
            lines.append(f"离职临时工 {plan.left} 人已忽略。")
        if plan.problems:
            lines.append(f"\n以下 {len(plan.problems)} 个号码未处理：\n" + "\n".join(f"· {p}" for p in plan.problems[:SHOW]))
        text = "\n".join(lines) + current
        self._safe_log("summary", dict(base), f"{detail} ok={len(done)} had={len(had)} would={len(would)} "
                                              f"failed={len(failed)} multi={len(plan.multi)}")
        if failed or abort:
            return Outcome(ESCALATE, text, abort or f"{len(failed)} 人写入失败：" + "；".join(w.user_no for w, _ in failed[:SHOW]))
        if dry:
            return Outcome(DRY, text)
        return Outcome(DONE if done else NOOP, text)


def _group_paths(paths: list[str]) -> list[tuple[str, list[str]]]:
    """["运力规划/运输管理/出发到达管理", ".../出发到达管理/查看", ...] -> [(上级路径, [叶子, ...])]: one line per parent,
    the leaves joined, so 13 menus read as a few lines instead of a wall of long paths."""
    parents = {p for p in paths}
    out: dict[str, list[str]] = {}
    for p in paths:
        parts = p.split("/")
        if not any(q.startswith(p + "/") for q in parents):          # a menu with sub-menus is only a container: skip it
            out.setdefault("/".join(parts[:-1]), []).append(parts[-1])
    return list(out.items())


def _menu_list_lines(paths: list[str], target_path: str, remove: bool = False) -> list[str]:
    """The menus a person has now, readable: this time's menus first (🆕), then one block per parent with one leaf per line."""
    groups = _group_paths(paths)
    fresh = lambda parent, leaf: f"{parent}/{leaf}".strip("/").startswith(target_path)         # noqa: E731
    mine = [(pa, [lf for lf in leaves if fresh(pa, lf)]) for pa, leaves in groups]
    rest = [(pa, [lf for lf in leaves if not fresh(pa, lf)]) for pa, leaves in groups]
    out: list[str] = []
    shown = 0
    total = sum(len(lv) for _, lv in groups)
    sections = ([] if remove else [("🆕 **本次新增的**", mine)]) + [("**目前剩下的**" if remove else "**原有的**", rest)]
    for title, blocks in sections:
        blocks = [b for b in blocks if b[1]]
        if not blocks:
            continue
        out.append(title)
        for parent, leaves in blocks:
            if shown >= MAX_NAMES:
                break
            out.append(f"▸ {parent or '（顶层）'}（{len(leaves)}）")
            for lf in leaves:
                if shown >= MAX_NAMES:
                    break
                out.append(f"　· {lf}")
                shown += 1
    if shown < total:
        out.append(f"…还有 {total - shown} 项没显示（共 {total} 项）")
    return out


def _people_columns(plan: Plan, done, had, would, failed, remove: bool, dry: bool) -> list[dict]:
    """One row per person in columns: 工号 · 姓名 | 所属组织 | 结果. Everybody the request named and could pin down is listed."""
    verb = "移除" if remove else "新增"
    bad = {w.user_id_str: str(r)[:40] for w, r in failed}
    state = {}
    for w in done:
        state[w.user_id_str] = f"✅ 已{verb}"
    for w in had:
        state[w.user_id_str] = f"⏭ 本来就{'没有' if remove else '有'}，跳过"
    for w in would:
        state[w.user_id_str] = f"🧪 将{verb}"

    def cell(text: str, weight: int, bold: bool = False) -> dict:
        return {"tag": "column", "width": "weighted", "weight": weight, "vertical_align": "top",
                "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": f"**{text}**" if bold else text}}]}

    def line(a: str, b: str, c: str, bold: bool = False) -> dict:
        return {"tag": "column_set", "flex_mode": "none", "background_style": "grey" if bold else "default",
                "columns": [cell(a, 3, bold), cell(b, 3, bold), cell(c, 3, bold)]}
    rows = [line("工号 · 姓名", "所属组织", "结果", True)]
    for w in plan.single[:SHOW]:
        who = f"{w.job_number or w.user_no} · {w.name or w.name_masked}" + (f"\n{w.phone}" if w.phone else "")
        res = f"❌ {bad[w.user_id_str]}" if w.user_id_str in bad else state.get(w.user_id_str, "⏸ 未处理")
        rows.append(line(who, "、".join(w.groups) or "-", res))
    for w in plan.multi[:SHOW]:
        rows.append(line(f"{w.job_number or w.user_no} · {w.name or w.name_masked}", "、".join(w.groups) or "-", "⚠️ 多站点，未改"))
    if len(plan.single) > SHOW:
        rows.append({"tag": "div", "text": {"tag": "lark_md", "content": f"…等共 {len(plan.single)} 人"}})
    return rows


def _result_card(plan: Plan, label: str, dry: bool, done, had, would, failed, abort, rows: list[dict], remove: bool,
                 kind: str) -> dict:
    verb = "移除" if remove else "新增"
    nothing = not dry and not done and not failed and bool(had)           # everybody already was as asked: nothing changed
    total = len(plan.single) + len(plan.multi) + len(plan.problems)      # everybody the request named
    title = "试运行" if dry else f"已完成 {len(done)}/{total}"             # x = people changed, y = everybody asked for
    color = "yellow" if dry else ("red" if kind == ESCALATE else ("green" if done else "grey"))
    t = plan.target
    n = len(plan.single)
    who = "指定手机号或工号" if t.group is None else "单站点临时工"
    chips = []
    if dry:
        chips.append(f"🧪 **将{verb} {len(would)} 人**")
    elif done or not had:                                  # "已移除 0 人" next to "本来就没有 1 人" says the same thing twice, and reads as a joke
        chips.append(f"✅ **已{verb} {len(done)} 人**")
    if had:
        chips.append(f"⏭ {'本来就没有' if remove else '本来就有，已跳过'} {len(had)} 人")
    if failed:
        chips.append(f"❌ **失败 {len(failed)} 人**")
    head = (f"**{label}**\n👤 **{'移除谁的权限' if remove else '新增谁的权限'}**（{who} 共 {n} 人）\n\n"
            + "　".join(chips))                      # whose permissions, right at the top
    els: list[dict] = [{"tag": "div", "text": {"tag": "lark_md", "content": head}}]
    els += _people_columns(plan, done, had, would, failed, remove, dry)
    if failed:
        els.append({"tag": "div", "text": {"tag": "lark_md", "content": "**失败：**\n" + "\n".join(
            f"· {w.user_no}（{str(r)[:60]}）" for w, r in failed[:SHOW])}})
    if abort and (n - len(done) - len(had) - len(would) - len(failed)):
        els.append({"tag": "div", "text": {"tag": "lark_md", "content":
                    f"⚠️ 已中止，还有 {n - len(done) - len(had) - len(would) - len(failed)} 人未处理，请人工检查后重发（已处理的会被跳过）。"}})
    if rows:
        els.append({"tag": "hr"})
        els.append({"tag": "div", "text": {"tag": "lark_md", "content": f"**目前的菜单权限**（{t.system_label}）"}})
        for r in rows:
            if r["err"]:
                body = f"**{r['who']}**\n读取失败，请到 DMS 页面查看"
            elif r["counts_only"]:
                body = f"**{r['who']}**\n共 {r['total']} 项（{t.system_label} {len(r['mine'])} 项，其他系统 {r['other']} 项）"
            else:
                lines = [f"**{r['who']}**　{t.system_label} {len(r['mine'])} 项" + (f"，其他系统 {r['other']} 项" if r["other"] else "")]
                lines += _menu_list_lines(r["mine"], t.menu_path, remove)
                body = "\n".join(lines)
            els.append({"tag": "div", "text": {"tag": "lark_md", "content": body}})
    extra = []
    if plan.multi:
        extra.append(f"多站点临时工 {len(plan.multi)} 人没有修改（上表标 ⚠️），请人工确认。")
    if plan.left:
        extra.append(f"离职临时工 {plan.left} 人已忽略。")
    if plan.problems:
        extra.append(f"**以下 {len(plan.problems)} 个号码未处理：**\n" + "\n".join(f"· {p}" for p in plan.problems[:SHOW]))
    if extra:
        els.append({"tag": "hr"})
        els.append({"tag": "div", "text": {"tag": "lark_md", "content": "\n\n".join(extra)}})
    if done and not dry:
        els.append({"tag": "note", "elements": [{"tag": "plain_text", "content":
                    "发「撤回」可以取消这次" + ("移除" if remove else "新增") + "的权限。"}]})
    return {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": title}, "template": color}, "elements": els}


def _confirm_card(plan: Plan, ctx: Ctx, dry: bool, nonce: str, phones: tuple[str, ...] = (), remove: bool = False) -> dict:
    t = plan.target
    who = "指定手机号或工号的内部员工" if t.group is None else "单站点临时工"
    where = "" if t.group is None else f"**站点**：{t.group.name}\n"
    # who it is for comes FIRST, so the requester sees at a glance whose permissions these are
    body = (f"**{'👤 给谁减权限' if remove else '👤 给谁加权限'}（{who}）：{len(plan.single)} 人**\n{_people(plan.single, plan.held, remove)}\n\n"
            f"{where}**菜单系统**：{t.system_label}\n**菜单**：{t.menu_path}（含上下级共 {len(t.entries)} 项）")
    if plan.multi:
        body += f"\n\n**多站点临时工 {len(plan.multi)} 人 —— 不会修改，请人工确认：**\n{_people(plan.multi)}"
    if plan.problems:
        body += f"\n\n**{len(plan.problems)} 个号码未处理：**\n" + "\n".join(f"· {p}" for p in plan.problems[:SHOW])
    tail = ("只去掉上面这个菜单和它的下级（上级菜单若因此空了也一并去掉），其他权限原样保留。点确认后才会写入。" if remove
            else "追加权限，不会删除已有权限。点确认后才会写入。")
    if dry:
        tail = "**【试运行】点确认只预览，不会写入 DMS。**\n" + tail
    return {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "减菜单权限" if remove else "批量加菜单权限"},
                       "template": "red" if remove else "orange"},
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": f"{body}\n\n{tail}"}},
                {"tag": "action", "actions": [{
                    "tag": "button", "type": "danger",
                    "text": {"tag": "plain_text", "content": f"确认（{len(plan.single)} 人）"},
                    "value": {"act": "grant", "requester": ctx.requester,
                              "gid": t.group.group_id if t.group else None, "phones": list(phones),
                              "st": t.system_type, "mid": t.menu_id, "dry": dry, "nonce": nonce, "rm": remove,
                              "n": len(plan.single)}}]}]}


def confirm_card(plan: Plan, ctx: Ctx, dry: bool, nonce: str, phones: tuple[str, ...] = (), remove: bool = False) -> dict:
    return with_cancel(_confirm_card(plan, ctx, dry, nonce, phones, remove), ctx.requester, "grant", nonce)


def confirm_card_multi(plans: list[Plan], ctx: Ctx, dry: bool, nonce: str, phones: tuple[str, ...], remove: bool = False) -> dict:
    """One card for several menus granted to the same people."""
    first = plans[0]
    rows = []
    for i, p in enumerate(plans, 1):
        t = p.target
        have = len(p.held - {""}) if p.held else 0
        rows.append(f"{i}. {t.system_label} / {t.menu_path}（含上下级共 {len(t.entries)} 项）" + (f" ✅{have} 人已有" if have else ""))
    body = (f"**{'👤 给谁减权限' if remove else '👤 给谁加权限'}（指定手机号或工号的内部员工）：{len(first.single)} 人**\n{_people(first.single)}\n\n"
            f"**要{'减' if remove else '加'}的 {len(plans)} 个菜单：**\n" + "\n".join(rows))
    if first.problems:
        body += f"\n\n**{len(first.problems)} 个号码未处理：**\n" + "\n".join(f"· {x}" for x in first.problems[:SHOW])
    tail = ("只去掉上面这几个菜单和它们的下级，其他权限原样保留。点确认后才会依次写入。" if remove
            else "追加权限，不会删除已有权限。点确认后才会依次写入。")
    if dry:
        tail = "**【试运行】点确认只预览，不会写入 DMS。**\n" + tail
    card = {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": f"{'减菜单权限' if remove else '批量加菜单权限'}（{len(plans)} 个菜单）"},
                       "template": "red" if remove else "orange"},
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": f"{body}\n\n{tail}"}},
                {"tag": "action", "actions": [{
                    "tag": "button", "type": "danger",
                    "text": {"tag": "plain_text", "content": f"确认（{len(first.single)} 人 × {len(plans)} 个菜单）"},
                    "value": {"act": "grant_multi", "requester": ctx.requester, "phones": list(phones),
                              "menus": [[p.target.system_type, p.target.menu_id] for p in plans],
                              "dry": dry, "nonce": nonce, "n": len(first.single), "rm": remove}}]}]}
    return with_cancel(card, ctx.requester, "grant_multi", nonce)


def choice_card(out: "ChoiceOutcome", ctx: Ctx, dry: bool, nonce: str,
                phones: tuple[str, ...] = (), asked: str = "") -> dict:
    remove = out.remove
    """One button per candidate menu. A tap only continues to the usual confirm card; nothing is granted here."""
    site = out.site
    who = f"给 {len(phones)} 个号码" if phones else (f"给站点 {site} 的单站点临时工" if site else "")
    els = [{"tag": "div", "text": {"tag": "lark_md", "content":
            f"**{asked or '这个菜单名'}** 匹配到 {len(out.options)} 个菜单{('，' + who) if who else ''}。\n**点你要{'减' if remove else '开'}的那一个**，点完还会再弹确认卡，确认后才会{'移除' if remove else '授权'}："}}]
    for key, label, path, mid in out.options:
        els.append({"tag": "action", "actions": [{
            "tag": "button", "type": "default", "text": {"tag": "plain_text", "content": f"{label} / {path}"},
            "value": {"act": "grant_pick", "requester": ctx.requester, "st": key, "mid": mid, "site": site,
                      "phones": list(phones), "dry": dry, "nonce": nonce, "ts": int(time.time()), "rm": remove}}]})
    return {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "要减哪个菜单？" if remove else "要开哪个菜单？"}, "template": "blue"},
            "elements": els}
