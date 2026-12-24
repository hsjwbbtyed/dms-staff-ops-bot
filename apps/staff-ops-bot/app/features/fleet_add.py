"""Feature: put an EXTERNAL employee (driver) into an organisation (车队 or 站点) with a post.

Command: `添加 <手机号> <组织名> <岗位名>`, the three in any order, e.g. `添加 7725550001 LDJ-M88 Driver`.
  phone  = external employee, must match exactly one active person whose detail phone agrees.
  group  = 所属组织 name from DMS (LDJ-M88 = 车队 under station LDJ01; LDJ01 = 站点), exact, case-insensitive.
  post   = a post the operator may assign in that group (listGroupPostLessCurrWeight), exact name or code.
Effect = what the 修改 dialog sends (HAR): the person's baseUserGroupsDTOList plus this assignment.
  * not in the group yet  -> group joins the list with [post]
  * already in the group  -> post is appended to that group's postList (already there = no-op)
A second 车队 is fine when it has the SAME 供应商 as the ones he holds (people hold many *-TGD). A different supplier is
checked up front (group-info/listAllWeb supplierId): the card then offers a TRANSFER (drop the other-supplier 车队, add this
one) that needs its own click; DMS's own refusal ("所属组织不能有多个供应商") is still relayed if the check could not run.
`移除 <手机号> <组织名> <岗位>` (also 移出 / 去掉 / 删除 / remove: all the same) is the reverse, ONE post at a time
(HAR-verified: the dialog sends the group's postList without that post, `groups` untouched). Taking out the last
post of a group is refused: no HAR shows how DMS treats an empty postList.
`换车队 <手机号> <新车队>` moves him from the 车队 he is in now (found automatically; name it too when he holds
several) to the new one, keeping his posts. Refused when the new 车队 may not hand out one of those posts.
Two steps like reset: prepare() -> confirm card -> execute() (re-reads everything; the card may be stale).
"""
from __future__ import annotations

import contextvars
import difflib
import logging
from concurrent.futures import ThreadPoolExecutor
import re
import time
from dataclasses import dataclass, replace

from ..core.audit import Audit
from ..core.parallel import SKIPPED, WRITE_WORKERS, run_all
from ..core.textkey import norm_key
from ..core.card import with_cancel
from ..core.dms import per_user, ACTIVE, STATUS_NAME, DmsAuthError, DmsClient, DmsError, Group, Staff, same_phone
from ..core.outcome import (CONFIRM, DONE, DRY, ESCALATE, INVALID, NOOP, NOTFOUND, TOKEN_HELP, Ctx,
                            Outcome)
from ..core.security import validate_phone

log = logging.getLogger(__name__)
FEATURE = "fleet_add"
KIND = {2: "车队", 3: "站点"}

USAGE_REMOVE = "格式：移除 <手机号> <组织或车队> <岗位>（一次一个，顺序不限），如：移除 7725550001 LDJ-M88 DSP Driver Lead"
MAX_SUGGEST = 8                     # near-match fleet names offered as buttons
USAGE_SWAP = "格式：换车队 <手机号> <新车队>（顺序不限，原车队自动识别；他挂着多个车队时把要换掉的也写上），如：换车队 7725550001 LDJ-M88"
USAGE = "格式：添加 <手机号> <组织或车队> <岗位>（顺序不限），如：添加 7725550001 LDJ-M88 Driver"


PIN: contextvars.ContextVar = contextvars.ContextVar("fleet_pin", default=None)    # the Staff already found by his 员工ID: never look him up by phone again
PICK: contextvars.ContextVar[str] = contextvars.ContextVar("fleet_pick", default="")   # user_id_str the requester tapped


@dataclass(frozen=True)
class StaffChoice(Outcome):
    """Several ACTIVE employees carry this phone number: `options` are Staff records (name/phone from the detail record);
    the bot shows one button each and re-runs the command for the one tapped (PICK)."""
    options: tuple = ()


@dataclass(frozen=True)
class FleetSuggest(Outcome):
    """The typed 车队 name matches nothing: `options` = names that look like it, `word` = what was typed. The bot shows one
    button per name; a tap re-runs the command with that name instead of the typed word."""
    options: tuple = ()
    word: str = ""
    label: str = "车队"          # what is being chosen: "车队" or "岗位"
    headline: str = ""           # the card's own first line, when the default wording does not fit


@dataclass(frozen=True)
class InternalOnly(Outcome):
    """The number is an INTERNAL employee, not a driver. `text` explains it (the fallback when the bot does not go on);
    the bot hands `staff` to the internal-post service for 添加 / 移除 岗位."""
    staff: object = None


@dataclass(frozen=True)
class SwapChoice(Outcome):
    """He holds several fleets and the command named only the new one: `options` = ((old Group, post names), ...).
    The bot shows one button per old fleet; a tap re-runs the command with that fleet's name added."""
    options: tuple = ()
    staff: object = None
    new: object = None


def _norm(s: str) -> str:
    return norm_key(s)


_MARK = {"add_group": lambda p: "本次新增", "add_post": lambda p: f"本次新增岗位 {p}", "transfer": lambda p: "本次新增",
         "remove_post": lambda p: f"本次移除岗位 {p}"}


def _org_key(s: str) -> str:
    """Normalised organisation word without a trailing/leading 站点 / 车队 / 组织 label."""
    return re.sub(r"站点|车队|组织", "", _norm(s))


@dataclass(frozen=True)
class Plan:
    staff: Staff
    group: Group
    post_id: int
    post_name: str
    kind: str                    # "add_group" | "add_post" | "remove_post"
    dtos: tuple[dict, ...]       # the full baseUserGroupsDTOList to save
    phone: str
    remove: bool = False
    drop: tuple[tuple[int, str, str], ...] = ()   # transfer: (groupId, name, supplier) of the other-supplier 车队 to leave
    new_supplier: str = ""
    task_line: str = ""                           # card warning about his 派送任务 ("" = none / unknown)


@dataclass(frozen=True)
class RemoveChoice:
    """Several of his posts fit the words: the card offers one button per post."""
    staff: Staff
    group: Group
    candidates: tuple[tuple[int, str], ...]
    phone: str
    text: str


@dataclass(frozen=True)
class MultiPlan:
    staff: Staff
    group: Group
    adds: tuple[tuple[int, str], ...]       # posts that will be added (already-held ones are in `notes`)
    removes: tuple[tuple[int, str], ...]
    notes: tuple[str, ...]                  # parts that need no change
    dtos: tuple[dict, ...]                  # the full baseUserGroupsDTOList to save
    phone: str


@dataclass(frozen=True)
class SwapPlan:
    staff: Staff
    new_group: Group
    old_group: Group
    posts: tuple[tuple[int, str], ...]      # his posts in the old 车队, carried over unchanged
    dtos: tuple[dict, ...]                  # the full baseUserGroupsDTOList to save
    phone: str
    old_supplier: str = ""
    new_supplier: str = ""
    task_line: str = ""                     # card warning about his 派送任务 ("" = none / unknown)


@dataclass(frozen=True)
class SwapBatchPlan:
    plans: tuple                   # SwapPlan, one per person that can be moved
    problems: tuple                # "<号码>：reason" for the ones that cannot (listed on the card, never touched)


MAX_SWAP_BATCH = 20


def _describe_multi(plan: MultiPlan) -> str:
    parts = []
    if plan.adds:
        parts.append("追加岗位「" + "」「".join(n for _, n in plan.adds) + "」")
    if plan.removes:
        parts.append("移除岗位「" + "」「".join(n for _, n in plan.removes) + "」")
    return "，并".join(parts)


MAX_SITE_FLEETS = 80
MAX_BATCH = 20
_STOP = ("DMS 登录已失效", "DMS 提示请求过于频繁", "DMS 调用失败", "机器人内部错误")


@dataclass(frozen=True)
class BatchPlan:
    plans: tuple                 # of Plan: the changes that will be made
    problems: tuple              # of str: "<phone>：<why this line is not done>"


def _dtos(detail: dict) -> list[dict]:
    return [{"groupId": g["groupId"], "postList": list(g.get("postList") or [])}
            for g in detail.get("baseUserGroupsInfoVOS") or []]


class FleetService:
    def __init__(self, dms: DmsClient, audit: Audit, dry_run: bool):
        self.dms, self.audit, self.dry_run = dms, audit, dry_run
        self.undo = None                      # UndoStore, set by the bot: a snapshot is taken before every write
        self.tasks = None                     # TaskBackup, set by the bot: his 派送任务 are copied before he loses a 车队/岗位

    def _backup_tasks(self, ctx: Ctx, user_id_str: str, detail: dict, what: str, new_dtos, base: dict) -> Outcome | None:
        """Before a write that takes a 车队 or a 岗位 away: copy his tasks and waybills. None = done (or nothing to protect);
        an Outcome = the copy failed, the caller must return it WITHOUT writing."""
        if not self.tasks:
            return None
        have = {(int(g["groupId"]), int(p)) for g in detail.get("baseUserGroupsInfoVOS") or [] for p in g.get("postList") or []}
        keep = {(int(d["groupId"]), int(p)) for d in new_dtos for p in d.get("postList") or []}
        if not (have - keep):
            return None
        try:
            n_tasks, n_way = self.tasks.save(FEATURE, ctx.requester, detail, what)
        except Exception as e:  # noqa: BLE001 - TaskBackupError or anything else
            self.audit.log(event="task_backup_failed", target_user_no=str(detail.get("userNo", "")), detail=repr(e)[:200], **base)
            return Outcome(ESCALATE, f"员工ID {detail.get('userNo', '')} 名下的任务没能先备份，所以没有做任何修改。请稍后重试，仍不行请找 IT。",
                           f"task backup failed: {e!r}"[:300])
        self.audit.log(event="task_backup", target_user_no=str(detail.get("userNo", "")),
                       detail=f"tasks={n_tasks} waybills={n_way}", **base)
        return None

    def _save(self, ctx: Ctx, user_id_str: str, detail: dict, what: str, write) -> dict:
        """Snapshot, write, read back. A snapshot that cannot be stored stops the write; a failed write marks it failed."""
        sid = self.undo.snapshot(FEATURE, ctx.requester, user_id_str, detail, what) if self.undo else None
        try:
            write()
        except Exception:
            if sid:
                self.undo.failed(sid)
            raise
        after = self.dms.get_detail(user_id_str)
        if sid:
            self.undo.applied(sid, after)         # stored even if verification fails: what DMS holds now can be undone
        return after

    def _base(self, ctx: Ctx, dry: bool, **kw) -> dict:
        return dict(feature=FEATURE, requester=ctx.requester, chat_id=ctx.chat_id, message_id=ctx.message_id,
                    target_kind="external", dry_run=dry, **kw)

    # ------------------------------------------------------------------ resolving
    @staticmethod
    def _near_names(lists: list[list[str]], groups: list[Group], by_name: dict) -> list[str]:
        """Names that look like what was typed (contains it, shares a part of TPA-TGD, or a letter or two off)."""
        near: list[str] = []
        for w in (w for ws in lists for w in ws):
            if len(w) >= 3:
                near += [g.name for g in groups if _norm(w) in _norm(g.name)]
            if "-" in w:                                      # TPA-TGD: nothing by that name, show TPA-* / *-TGD
                parts = [x for x in w.split("-") if len(x) >= 3]
                near += [g.name for g in groups if any(_norm(x) in _norm(g.name) for x in parts)][:6]
            if len(w) >= 4:                                   # a typo: one or two letters off
                close = difflib.get_close_matches(_norm(w), list(by_name), n=3, cutoff=0.8)
                near = [by_name[c].name for c in close] + near
        return list(dict.fromkeys(near))

    def _lookup_group(self, lists: list[list[str]]) -> tuple[Group | None, tuple[int, int] | None, Outcome | None]:
        """The one word, in any of the given word lists, that names an organisation -> (group, (list, word) position)."""
        groups = self.dms.list_groups()
        by_name = {_norm(g.name): g for g in groups}

        def hit(w: str) -> Group | None:
            return by_name.get(_norm(w)) or (by_name.get(_org_key(w)) if _org_key(w) != _norm(w) else None)

        pos = [(li, wi) for li, ws in enumerate(lists) for wi, w in enumerate(ws) if hit(w)]
        if len(pos) > 1:
            names = "、".join(lists[li][wi] for li, wi in pos)
            return None, None, Outcome(INVALID, f"同时匹配到多个组织（{names}），请只写一个组织名。")
        if not pos:
            near = self._near_names(lists, groups, by_name)
            hint = f" 你是不是想写：{'、'.join(dict.fromkeys(near[:6]))}？" if near else ""
            code = next((w for ws in lists for w in ws if "-" in w), "")
            what = f"组织/车队「{code}」" if code else "组织/车队名（如 LDJ-M88）"
            return None, None, Outcome(NOTFOUND, f"没有找到{what}。{hint}")
        li, wi = pos[0]
        return hit(lists[li][wi]), (li, wi), None

    def site_fleets(self, words: tuple[str, ...]) -> str:
        """Read-only: every 车队 (DSP) under a 站点 (HAR: a fleet's parentId is its site's groupId)."""
        groups = self.dms.list_groups()
        by_name = {_norm(g.name): g for g in groups}
        words = self._fuse(words)
        hit = next((by_name[k] for w in words if (k := _norm(w)) in by_name or (k := _org_key(w)) in by_name), None)
        if hit is None:
            sites = [g.name for g in groups if g.type == 3]
            near = [n for w in words for n in sites if len(w) >= 2 and _norm(w) in _norm(n)][:6] + \
                   [by_name[c].name for w in words for c in difflib.get_close_matches(_norm(w), [_norm(n) for n in sites], n=3, cutoff=0.7)]
            return f"没有找到站点「{' '.join(words)}」。" + (f"你是不是想查：{'、'.join(dict.fromkeys(near[:6]))}？" if near else "请核对站点名称，如 DFW01。")
        if hit.type == 2:
            parent = next((g for g in groups if g.group_id == hit.parent_id), None)
            return f"{hit.name} 是车队" + (f"，属于站点 {parent.name}。要看这个站点下的所有车队：查站点车队 {parent.name}" if parent else "，不是站点。")
        if hit.type != 3:
            return f"{hit.name} 不是站点，没有「站点下的车队」。"
        fleets = sorted((g for g in groups if g.type == 2 and g.parent_id == hit.group_id), key=lambda g: g.name.casefold())
        if not fleets:
            return f"站点 {hit.name} 下没有车队。"
        shown = fleets[:MAX_SITE_FLEETS]
        more = f"\n…等共 {len(fleets)} 个，只显示前 {MAX_SITE_FLEETS} 个" if len(fleets) > len(shown) else ""
        return f"站点 {hit.name} 下共 {len(fleets)} 个车队：\n" + "\n".join(f"· {g.name}" for g in shown) + more

    def org_exists(self, words: tuple[str, ...]) -> str:
        """Read-only: is each word an organisation / 车队 / 站点 in DMS? One line per word."""
        groups = self.dms.list_groups()
        by_name = {_norm(g.name): g for g in groups}
        kind = {2: "车队", 3: "站点"}
        lines = []
        for w in self._fuse(words):
            g = by_name.get(_norm(w)) or by_name.get(_org_key(w))
            if g:
                lines.append(f"✅ {g.name} 存在（{kind.get(g.type, '组织')}）")
                continue
            near = [x.name for x in groups if len(w) >= 3 and _norm(w) in _norm(x.name)]
            near += [by_name[c].name for c in difflib.get_close_matches(_norm(w), list(by_name), n=3, cutoff=0.8)]
            lines.append(f"❌ 没有「{w}」" + (f"。相近的：{'、'.join(dict.fromkeys(near[:6]))}" if near else ""))
        return "\n".join(lines)

    def _fuse(self, words: tuple[str, ...]) -> tuple[str, ...]:
        """"转到 IAH TOS" / "LDJ M 88": neighbouring words (2-3) that together spell an organisation become that organisation's
        name. Only when the run really is a group in DMS, so post words are never glued together."""
        if len(words) < 2:
            return words
        by_name = {_norm(g.name): g.name for g in self.dms.list_groups()}
        out: list[str] = []
        i = 0
        while i < len(words):
            for n in (3, 2):
                if i + n <= len(words) and (hit := by_name.get(_norm("".join(words[i:i + n])))):
                    out.append(hit)
                    i += n
                    break
            else:
                out.append(words[i])
                i += 1
        return tuple(out)

    def split_orgs(self, words: tuple[str, ...]) -> tuple[list[Group], tuple[str, ...]]:
        """Every word that names an organisation (in written order, no repeats) and the words that are left (the post).
        `添加 GL700963 BDL01, BDR01 Operation Support Specialist` -> ([BDL01, BDR01], ("Operation", "Support", "Specialist"))."""
        groups = self.dms.list_groups()
        by_name = {_norm(g.name): g for g in groups}
        found, rest = {}, []
        for w in self._fuse(words):
            g = by_name.get(_norm(w)) or (by_name.get(_org_key(w)) if _org_key(w) != _norm(w) else None)
            if g:
                found.setdefault(g.group_id, g)
            else:
                rest.append(w)
        return list(found.values()), tuple(rest)

    @staticmethod
    def _without_name(text: str, name: str) -> str:
        """`text` without the words that are the person's own name ("Latonya Smith owner" for Latonya Smith -> "owner"): people
        often copy the name next to the number. Unchanged when no word of it is in there."""
        toks = {t.casefold() for t in re.split(r"[\s,]+", name or "") if t}
        words = text.split()
        kept = [w for w in words if w.casefold() not in toks]
        return " ".join(kept) if toks and len(kept) < len(words) else text

    def _group_and_post_text(self, words: tuple[str, ...]) -> tuple[Group | None, str, Outcome | None]:
        group, pos, bad = self._lookup_group([list(words)])
        if bad:
            return None, "", bad
        return group, " ".join(w for i, w in enumerate(words) if i != pos[1]), None

    _POST_SPLIT = re.compile(r"[\s,，、;；/&+和及与]+")

    @classmethod
    def post_word_hits(cls, posts, text: str) -> list[tuple[int, str]]:
        """Posts whose name contains EVERY piece of what was typed (pieces split at spaces, commas, 、 / 和; case, width and
        punctuation ignored). Needs at least two pieces: one piece is the plain "part of a name" rule above."""
        pieces = [k for k in (norm_key(t) for t in cls._POST_SPLIT.split(text)) if k]
        if len(pieces) < 2:
            return []
        return [(pid, name) for pid, name, _c in posts if all(k in norm_key(name) for k in pieces)]

    def _find_post(self, group: Group, text: str) -> tuple[tuple[int, str] | None, Outcome | None]:
        if not text.strip():
            return None, Outcome(INVALID, f"没有写岗位。{USAGE}")
        posts = self.dms.group_posts(group.group_id)
        hit = [(pid, name) for pid, name, code in posts if _norm(text) in (_norm(name), _norm(code))]
        if len(hit) == 1:
            return hit[0], None
        if len(hit) > 1:
            return None, Outcome(INVALID, f"岗位「{text}」匹配到多个，请写完整名称：{'、'.join(n for _, n in hit)}")
        # no exact name/code: accept a part of a name ("driver lead" -> "DSP Driver Lead") when it is unambiguous;
        # the confirm card shows the full name that was resolved
        loose = [(pid, name) for pid, name, _code in posts if _norm(text) in _norm(name)]
        if len(loose) == 1:
            return loose[0], None
        if len(loose) > 1:                                # several fit: one button each (a tap re-runs the command with that exact name)
            return None, FleetSuggest(INVALID, f"岗位「{text}」匹配到多个，请写得更完整一些：{'、'.join(n for _, n in loose)}",
                                      options=tuple(n for _, n in loose[:MAX_SUGGEST]), word=text, label="岗位")
        words = self.post_word_hits(posts, text)           # "签到，签退" -> "PDA仅签到、签退功能": every typed piece is somewhere in the name
        if len(words) == 1:
            return words[0], None
        if len(words) > 1:
            return None, FleetSuggest(INVALID, f"岗位「{text}」匹配到多个，请写得更完整一些：{'、'.join(n for _, n in words)}",
                                      options=tuple(n for _, n in words[:MAX_SUGGEST]), word=text, label="岗位")
        names = "、".join(n for _, n, _c in posts[:60]) or "（无）"
        if len(posts) > 60:
            names += f"…等共 {len(posts)} 个"
        near = self._near_posts(text, [n for _, n, _c in posts])
        if near:                                          # a typo ("specilist"): one button per look-alike post
            return None, FleetSuggest(NOTFOUND, f"在 {group.name} 下找不到你可分配的岗位「{text}」。你是不是想写：{'、'.join(near)}？可选：{names}",
                                      options=tuple(near), word=text, label="岗位")
        return None, Outcome(NOTFOUND, f"在 {group.name} 下找不到你可分配的岗位「{text}」。可选：{names}")

    def shared_similar_posts(self, groups: list[Group], text: str) -> list[str]:
        """The typed post exists nowhere, but these posts exist in EVERY one of the organisations and share a real word with it
        ("Station Operations Specialist" -> "DSP Customer Support Specialist"): to offer as buttons, never picked for the person."""
        words = {w for w in re.split(r"[^\w]+", text.casefold()) if len(w) >= 4}
        if not words or not groups:
            return []
        common: dict[str, int] | None = None
        for g in groups:
            names = {n for _p, n, _c in self.dms.group_posts(g.group_id)}
            common = {n: 1 for n in names} if common is None else {n: 1 for n in common if n in names}
        return [n for n in sorted(common or {}) if words & {w for w in re.split(r"[^\w]+", n.casefold()) if len(w) >= 4}][:MAX_SUGGEST]

    @staticmethod
    def _near_posts(text: str, names: list[str]) -> list[str]:
        """Posts whose words each match one typed word closely ("station operation specilist" -> "Station Operations Specialist")."""
        typed = [w for w in re.split(r"[\s,，、]+", text.casefold()) if w]
        if not typed:
            return []
        scored: list[tuple[float, str]] = []
        for n in names:
            toks = [w for w in re.split(r"[^\w]+", n.casefold()) if w]
            if not toks:
                continue
            ratios = []
            for w in typed:
                best = max((difflib.SequenceMatcher(None, w, t).ratio() for t in toks), default=0)
                ratios.append(best)
            if min(ratios) >= 0.75:
                scored.append((sum(ratios) / len(ratios) - 0.01 * abs(len(toks) - len(typed)), n))
        scored.sort(key=lambda x: -x[0])
        return [n for _s, n in scored[:5]]

    def _find_held_post(self, group: Group, text: str, have: set[int], who: str
                        ) -> tuple[tuple[int, str] | None, list[tuple[int, str]] | None, Outcome | None]:
        """Removal: match the words against the posts the person actually HAS in this organisation.
        -> (the post, None, None) when exactly one held post fits; (None, candidates, None) when several held posts fit
        (the card then lets the requester pick); (None, None, outcome) otherwise. Words that fit no post of the
        organisation at all (a typo) get the usual 'not found, here is what exists' answer."""
        if not text.strip():
            return None, None, Outcome(INVALID, f"没有写岗位。{USAGE_REMOVE}")
        posts = self.dms.group_posts(group.group_id)
        key = _norm(text)
        exact = [(pid, name) for pid, name, code in posts if key in (_norm(name), _norm(code))]
        loose = [(pid, name) for pid, name, _c in posts if key in _norm(name)]
        if not exact and not loose:
            names = "、".join(n for _, n, _c in posts[:15]) or "（无）"
            return None, None, Outcome(NOTFOUND, f"在 {group.name} 下找不到你可分配的岗位「{text}」。可选：{names}")
        pick = [c for c in exact if c[0] in have] or [c for c in loose if c[0] in have]
        if len(pick) == 1:
            return pick[0], None, None
        if len(pick) > 1:
            return None, pick, None
        held = "、".join(n for p, n, _c in posts if p in have) or "无"
        return None, None, Outcome(NOOP, f"{who} 在 {group.name} 里没有名字含「{text}」的岗位，无需移除。现有岗位：{held}。")

    def _supplier_conflicts(self, dtos: list[dict], group: Group) -> tuple[list[tuple[int, str, str]], str]:
        """His current organisations whose supplier differs from `group`'s -> ([(gid, name, supplier)], new supplier).
        Organisations without a supplier (站点) never conflict. If the lookup fails DMS decides (its refusal is relayed)."""
        lookup = getattr(self.dms, "group_suppliers", None)
        if lookup is None:
            return [], ""
        try:
            by_id = {g.group_id: g for g in self.dms.list_groups()}
            cur = [(int(d["groupId"]), by_id[int(d["groupId"])].name) for d in dtos
                   if int(d["groupId"]) in by_id and int(d["groupId"]) != group.group_id]
            sup = lookup([group.name] + [n for _, n in cur])
        except DmsAuthError:
            raise
        except Exception:  # noqa: BLE001 - a pre-check only: if it cannot run, DMS still refuses a bad add itself
            log.exception("supplier lookup failed, leaving the decision to DMS")
            return [], ""
        mine = sup.get(group.name.casefold())
        if not mine:
            return [], ""
        return [(gid, n, sup[n.casefold()][1]) for gid, n in cur
                if n.casefold() in sup and sup[n.casefold()][0] != mine[0]], mine[1]

    def _plan(self, detail: dict, staff: Staff, group: Group, post: tuple[int, str], phone: str
              ) -> tuple[Plan | None, Outcome | None]:
        dtos = _dtos(detail)
        mine = next((d for d in dtos if int(d["groupId"]) == group.group_id), None)
        who = f"员工ID {staff.user_no}（{staff.name or staff.name_masked}）"
        if mine is not None:
            if post[0] in mine["postList"]:
                return None, Outcome(NOOP, f"{who} 在 {group.name} 里已经有岗位「{post[1]}」，无需修改。")
            mine["postList"].append(post[0])
            kind = "add_post"
        else:
            conf, new_sup = self._supplier_conflicts(dtos, group)
            if conf:                                  # other supplier: only a transfer can work, and it asks separately
                gone = {c[0] for c in conf}
                kept = [d for d in dtos if int(d["groupId"]) not in gone]
                kept.append({"groupId": group.group_id, "postList": [post[0]]})
                return Plan(staff, group, post[0], post[1], "transfer", tuple(kept), phone,
                            drop=tuple(conf), new_supplier=new_sup), None
            dtos.append({"groupId": group.group_id, "postList": [post[0]]})
            kind = "add_group"
        return Plan(staff, group, post[0], post[1], kind, tuple(dtos), phone), None

    def _plan_remove(self, detail: dict, staff: Staff, group: Group, post: tuple[int, str], phone: str
                     ) -> tuple[Plan | None, Outcome | None]:
        dtos = _dtos(detail)
        mine = next((d for d in dtos if int(d["groupId"]) == group.group_id), None)
        who = f"员工ID {staff.user_no}（{staff.name or staff.name_masked}）"
        if mine is None:
            return None, Outcome(NOOP, f"{who} 不在 {group.name} 里，无需移除。")
        if post[0] not in mine["postList"]:
            return None, Outcome(NOOP, f"{who} 在 {group.name} 里没有岗位「{post[1]}」，无需移除。")
        if len(mine["postList"]) == 1:
            return None, Outcome(INVALID, f"「{post[1]}」是 {who} 在 {group.name} 里的最后一个岗位，移除后该组织下就没有岗位了，"
                                          "让他整个退出这个组织，机器人没有验证过，不处理。办法：先给他加另一个岗位再移除这个；"
                                          "如果是要换去别的供应商的车队，用「添加 <手机号> <新车队> <岗位>」（跨供应商转车队，会退出旧车队）；其他情况请到 DMS 里处理。")
        mine["postList"].remove(post[0])
        return Plan(staff, group, post[0], post[1], "remove_post", tuple(dtos), phone, remove=True), None

    def phone_for_job(self, job: str, ctx: Ctx, any_status: bool = False) -> tuple[str | None, Outcome | None]:
        staff, phone, miss = self.staff_for_job(job, ctx, any_status)
        return phone, miss

    def staff_for_job(self, job: str, ctx: Ctx, any_status: bool = False, scope: str = ""
                      ) -> "tuple[Staff | None, str | None, Outcome | None]":
        """The driver's phone from his employee number (外部员工 call it 员工ID), read from DMS; the normal phone flow takes over.
        (None, Outcome) when he cannot be found or is not unique."""
        base = self._base(ctx, False, phone=job)
        if scope == "internal" and not any_status and not job.upper().startswith("GL"):
            try:                                         # the text said 内部: look among the internal employees first
                internal = (self.dms.search_internal_by_job_number("GL" + job) or self.dms.search_internal_by_job_number(job)
                            or self.dms.search_internal_by_user_no(job))
            except DmsAuthError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("internal-first lookup failed")
                internal = []
            if len(internal) == 1:
                x = internal[0]
                self.audit.log(event="internal_only", detail="employee number, scope internal", **base)
                return None, None, InternalOnly(INVALID, f"{job} 是内部员工：{x.name_masked}（组织 {x.group_names or '-'} · 岗位 {x.post_name or '-'}）。", staff=x)
        if job.upper().startswith("GL"):                         # GL… is an internal employee's number
            if not any_status:
                try:
                    internal = self.dms.search_internal_by_job_number(job.upper())
                except DmsAuthError:
                    raise
                except Exception:  # noqa: BLE001 - courtesy lookup
                    log.exception("internal lookup by GL number failed")
                    internal = []
                if len(internal) == 1:
                    x = internal[0]
                    self.audit.log(event="internal_only", detail="GL number is an internal employee", **base)
                    return None, None, InternalOnly(INVALID, f"{job} 是内部员工：{x.name_masked}（组织 {x.group_names or '-'} · 岗位 {x.post_name or '-'}）。",
                                                    staff=x)
            self.audit.log(event="not_found", detail="internal employee number", **base)
            return None, None, Outcome(NOTFOUND, f"{job} 是内部员工的工号。添加/移除岗位、换车队只适用于外部员工（司机）；"
                                           "内部员工要开菜单权限请用：加权限 <工号> <菜单名>。" if not any_status else
                                           f"{job} 是内部员工的工号。改在职 / 离职只适用于外部员工（司机）。")
        found = self.dms.search_external_by_user_no(job)
        if not found:
            try:                                          # not an external driver: is it an internal employee's number?
                internal = (self.dms.search_internal_by_job_number("GL" + job) or self.dms.search_internal_by_job_number(job)
                            or self.dms.search_internal_by_user_no(job))        # 6 digits: the 工号 is usually GL + digits (same order as 查询)
            except DmsAuthError:
                raise
            except Exception:  # noqa: BLE001 - a courtesy lookup only
                log.exception("internal lookup after an external employee-number miss failed")
                internal = []
            if internal:
                x = internal[0]
                self.audit.log(event="internal_only", detail="employee number is an internal employee", **base)
                return None, None, InternalOnly(INVALID, f"{job} 在外部员工里没有，但它是**内部员工**的工号：{x.name_masked}"
                                           f"（{STATUS_NAME.get(x.status, x.status)} · 组织 {x.group_names or '-'} · 岗位 {x.post_name or '-'}）。"
                                           + ("改在职 / 离职" if any_status else "添加/移除岗位、换车队")
                                           + "只支持外部员工（司机），机器人不能改内部员工的组织和岗位，请到 DMS「内部员工」里改，或找 IT。"
                                           + ("" if any_status else "要给内部员工开菜单权限请用：加权限 <工号> <菜单名>。"),
                                           staff=x if len(internal) == 1 else None)
            self.audit.log(event="not_found", **base)
            return None, None, Outcome(NOTFOUND, f"员工ID {job} 没查到（外部员工里没有）。")
        active = list(found) if any_status else [s for s in found if s.status == ACTIVE]
        if not active:
            self.audit.log(event="inactive", detail="all 离职", **base)
            return None, None, Outcome(INVALID, f"员工ID {job} 已离职，不能修改。")
        if len(active) > 1:
            reason = f"员工ID {job} 匹配到 {len(active)} 个外部员工"
            self.audit.log(event="escalate", detail=reason, **base)
            return None, None, Outcome(ESCALATE, f"{reason}，已转人工处理。", reason)
        detail = self.dms.get_detail(active[0].user_id_str)
        phone, _err = validate_phone(str(detail.get("phoneNumber") or ""))
        if not phone:
            reason = f"员工ID {job} 的手机号读不出来（{detail.get('phoneNumber')!r}）"
            self.audit.log(event="escalate", detail=reason, **base)
            return None, None, Outcome(ESCALATE, f"{reason}，已转人工处理。", reason)
        return active[0], phone, None

    def _load_staff(self, raw_phone: str, base: dict) -> tuple[tuple[Staff, dict, str] | None, Outcome | None]:
        phone, err = validate_phone(raw_phone)
        if not phone:
            self.audit.log(event="invalid_phone", phone=raw_phone, detail=err, **base)
            return None, Outcome(INVALID, err)
        base["phone"] = phone
        pin = PIN.get()
        found = [pin] if pin is not None else self.dms.search_external_by_phone(phone)
        if not found:
            try:                                  # not an external employee: is it an internal one? say so instead of "不存在"
                internal = self.dms.search_internal_by_phone(phone)
            except DmsAuthError:
                raise
            except Exception:  # noqa: BLE001 - only a courtesy lookup; never turn "not found" into a crash
                log.exception("internal lookup after an external miss failed")
                internal = []
            if internal:
                self.audit.log(event="internal_only", detail=f"{len(internal)} internal match(es)", **base)
                rows = "\n".join(f"· 工号 {x.job_number or x.user_no} {x.name_masked}　{STATUS_NAME.get(x.status, x.status)}　"
                                 f"组织 {x.group_names or '-'}　岗位 {x.post_name or '-'}" for x in internal[:3])
                return None, InternalOnly(INVALID, f"{phone} 在外部员工里没有，但在**内部员工**里查到了：\n{rows}\n"
                                              "添加/移除岗位、换车队目前只支持外部员工（司机），机器人不能改内部员工的组织和岗位，"
                                              "请到 DMS「内部员工」里改，或找 IT。要给内部员工开菜单权限请用：加权限 <手机号> <菜单名>。",
                                     staff=internal[0] if len(internal) == 1 else None)
            self.audit.log(event="not_found", **base)
            return None, Outcome(NOTFOUND, f"{phone} 不存在（外部员工、内部员工里都没有），请核对手机号后重发。如果这个账号刚创建，DMS 列表可能还没搜到，过几分钟再试。")
        pick = PICK.get()
        if pick:
            found = [s for s in found if s.user_id_str == pick]
            if not found:
                return None, Outcome(NOTFOUND, "你点选的员工已经查不到了，请重新发起。")
        elif len(found) > 1:
            active = [s for s in found if s.status == ACTIVE]
            if len(active) == 1:                                  # the others are 离职: obviously the active one
                self.audit.log(event="ignored_inactive", detail=f"{len(found) - 1} inactive duplicate(s)", **base)
                found = active
            elif not active:
                self.audit.log(event="inactive", detail=f"{len(found)} matches, all 离职", **base)
                return None, Outcome(INVALID, f"{phone} 匹配到 {len(found)} 个外部员工，但都已离职，不能修改。")
            else:
                self.audit.log(event="choose", detail=f"{len(active)} active matches", **base)
                opts = []
                for s in active[:8]:
                    try:
                        d = self.dms.get_detail(s.user_id_str)
                        s = replace(s, name=d.get("userName") or "", phone=d.get("phoneNumber") or phone)
                    except DmsAuthError:
                        raise
                    except DmsError:
                        pass
                    opts.append(s)
                return None, StaffChoice(INVALID, f"{phone} 匹配到 {len(active)} 个在职外部员工，请点选要处理的那一个。", options=tuple(opts))
        if len(found) > 1:
            reason = f"匹配到 {len(found)} 个外部员工"
            self.audit.log(event="escalate", detail=reason, **base)
            return None, Outcome(ESCALATE, f"{reason}，已转人工处理。", reason)
        staff = found[0]
        detail = self.dms.get_detail(staff.user_id_str)
        if not same_phone(detail.get("phoneNumber", ""), phone):
            reason = "详情中的手机号与查询手机号不一致"
            self.audit.log(event="escalate", target_user_no=staff.user_no, detail=reason, **base)
            return None, Outcome(ESCALATE, f"{reason}，已转人工处理。", reason)
        staff = replace(staff, name=detail.get("userName") or "", phone=detail.get("phoneNumber") or phone)
        if str(detail.get("status", "")) != ACTIVE:
            self.audit.log(event="inactive", target_user_no=staff.user_no, **base)
            return None, Outcome(INVALID, f"员工ID {staff.user_no} 已离职，不能修改。")
        return (staff, detail, phone), None

    def _segment_posts(self, group: Group, text: str) -> list[str]:
        """`text` read as a run of WHOLE post names of this organisation (no separators: "driver DSP manager DSP owner" ->
        Driver, DSP Manager, DSP Owner). The split with the fewest pieces wins. [] when the words are not exactly such a run."""
        names: dict[str, str] = {}
        for _pid, name, code in self.dms.group_posts(group.group_id):
            names.setdefault(_norm(name), name)
            if code:
                names.setdefault(_norm(code), name)
        toks = text.split()
        best: list[list[str] | None] = [[]] + [None] * len(toks)
        for i in range(1, len(toks) + 1):
            for j in range(i):
                if best[j] is None:
                    continue
                hit = names.get(_norm(" ".join(toks[j:i])))
                if hit and (best[i] is None or len(best[j]) + 1 < len(best[i])):
                    best[i] = best[j] + [hit]
        out = best[len(toks)] or []
        return list(dict.fromkeys(out))

    internal = None                       # InternalPostService, set by the bot: lets a batch line name an INTERNAL employee

    def prepare_batch(self, ops, ctx: Ctx, dry: bool = False, allow_internal: bool = False) -> tuple[Outcome, "BatchPlan | None"]:
        """`ops`: ("add" | "remove", phone, words) per line. Each line is checked exactly like a single request. The ones that can
        be done go on one confirm card; the others are listed with the reason (a line that needs a choice or a transfer
        confirmation has to be sent on its own)."""
        if len(ops) > MAX_BATCH:
            return Outcome(INVALID, f"一次最多 {MAX_BATCH} 行，你发了 {len(ops)} 行，请分批。"), None
        def check(op):
            """One line -> (problem or None, plan or None, DMS trouble?). Lines are checked a few at a time."""
            kind, phone, words = op
            label = phone
            tok, out, plan = None, None, None
            if re.fullmatch(r"(?i)gl\d{4,9}|\d{6}", phone):          # a line names the person by 员工ID / 工号
                try:
                    pinned, ph, miss = self.staff_for_job(phone, ctx)
                except DmsAuthError:
                    raise
                except Exception as e:  # noqa: BLE001
                    log.exception("batch employee-number lookup failed")
                    return f"{label}：DMS 调用失败（{e}）", None, False
                if isinstance(miss, InternalOnly) and miss.staff is not None:
                    out = miss                                          # decided below: an internal employee
                elif miss:
                    return f"{label}：{miss.text}", None, False
                else:
                    tok = PIN.set(pinned)                               # exactly this account, not whoever the phone finds
                    phone = ph
            if out is None:
                try:
                    out, plan = self.prepare(phone, words, ctx, dry, remove=(kind == "remove"))
                finally:
                    if tok is not None:
                        PIN.reset(tok)
            if isinstance(out, InternalOnly) and out.staff is not None:      # an internal employee on this line
                if not (allow_internal and self.internal):
                    return f"{label}：内部员工，只有管理员可以改（或请单独发）", None, False
                out, plan = self.internal.prepare(out.staff, words, ctx, dry, remove=(kind == "remove"))
                if out.kind == CONFIRM and plan is not None and not isinstance(plan, Plan):
                    return f"{label}：内部员工这一行要写多个组织，请单独发这一条", None, False
            if out.kind == CONFIRM and isinstance(plan, MultiPlan):
                return f"{label}：这一行要加多个岗位，要单独确认，请单独发这一条", None, False
            if out.kind == CONFIRM and isinstance(plan, Plan):
                if plan.kind == "transfer":
                    return f"{label}：这一条会让他退出另一个供应商的车队，要单独确认，请单独发这一条", None, False
                return None, plan, False
            if out.kind == CONFIRM:                              # RemoveChoice: several of his posts fit
                return f"{label}：有多个岗位符合，要单独选择，请单独发这一条（写具体一点的岗位名）", None, False
            return f"{label}：{out.text}", None, out.kind in (ESCALATE,) and out.text.startswith(_STOP)

        plans, problems, seen = [], [], set()
        results = run_all(ops, check, stop=lambda r: r[2])
        for (kind, phone, words), res in zip(ops, results):
            if res is SKIPPED:
                problems.append(f"{phone}：没有检查（前面 DMS 出了问题）")
                continue
            problem, plan, _trouble = res
            if plan is not None:
                key = (plan.staff.user_id_str, plan.group.group_id, plan.post_id, plan.remove)
                if key in seen:
                    problems.append(f"{phone}：和前面重复，只算一次")
                    continue
                seen.add(key)
                plans.append(plan)
            else:
                problems.append(problem)
        if not plans:
            return Outcome(INVALID, "没有可以执行的行：\n" + "\n".join(f"· {x}" for x in problems)), None
        return Outcome(CONFIRM, ""), BatchPlan(tuple(plans), tuple(problems))

    def execute_batch(self, items, dry: bool, ctx: Ctx, allow_internal: bool = False, progress=None) -> Outcome:
        """`items`: (user_id_str, group_id, post_id, phone, remove) from the confirm card. Each one goes through `execute`
        (re-read, re-check, snapshot, write, verify). One failing does not stop the others; DMS trouble does."""
        items = list(items)[:MAX_BATCH]
        done, same, failed, skipped, notes = [], [], [], [], []
        stop = False
        tick = progress or (lambda *_a: None)
        def one(item):
            uid, gid, pid, phone, rm = item[:5]
            internal = len(item) > 5 and bool(item[5])                  # a line that names an internal employee
            if internal and not (allow_internal and self.internal):
                return Outcome(INVALID, f"{phone}：内部员工，没有权限修改（只有管理员可以）")
            return (self.internal.execute if internal else self.execute)(str(uid), int(gid), int(pid), str(phone), dry, ctx, bool(rm))

        def progress_now(_n, res):
            fin = [r for r in res if r is not SKIPPED]
            ok = sum(1 for r in fin if r.kind in (DONE, DRY, NOOP))
            tick(ok, len(fin) - ok, len(items), "·")
        results = run_all(items, one, WRITE_WORKERS, stop=lambda o: o.kind == ESCALATE and o.text.startswith(_STOP), on_done=progress_now)
        for item, out in zip(items, results):
            if out is SKIPPED:
                skipped.append(str(item[3]))
                continue
            line = out.text.replace("\n", " ")
            if out.kind in (DONE, DRY):
                done.append(line)
            elif out.kind == NOOP:
                same.append(line)
            else:
                failed.append(line)
                if out.owner_note:
                    notes.append(out.owner_note)
        tick(len(done) + len(same), len(failed) + len(skipped), len(items), "")
        head = (f"批量添加 / 移除岗位：成功 {len(done)} 条" + (f"，无需修改 {len(same)} 条" if same else "")
                + (f"，失败 {len(failed)} 条" if failed else "") + (f"，未处理 {len(skipped)} 条" if skipped else "") + "。")
        lines = [head] + [f"✅ {x}" for x in done] + [f"➖ {x}" for x in same] + [f"⚠️ {x}" for x in failed] + \
                [f"⏸ {x}：没有处理（前面 DMS 出了问题），请稍后重发" for x in skipped]
        if done:
            lines.append("每个人都可以单独撤回：发「撤回 <手机号>」。")
        text = "\n".join(lines)
        return Outcome(ESCALATE, text, "\n".join(notes) or "批量添加/移除岗位有失败") if (failed or skipped) else Outcome(DONE, text)

    # ------------------------------------------------------------------ step 1
    def prepare(self, raw_phone: str, words: tuple[str, ...], ctx: Ctx, dry: bool = False,
                remove: bool = False) -> tuple[Outcome, Plan | None]:
        dry = dry or self.dry_run
        base = self._base(ctx, dry)
        if not words:
            return Outcome(INVALID, USAGE_REMOVE if remove else USAGE), None
        try:
            words = self._fuse(words)
            orgs, rest = self.split_orgs(words)
            if len(orgs) >= 2 and rest:                  # "添加 <号码> BDL01, BDR01 <岗位>": the same post in several organisations
                out, plan = self.prepare(raw_phone, (orgs[0].name, *rest), ctx, dry, remove=remove)
                if isinstance(out, InternalOnly) or out.kind != CONFIRM or isinstance(plan, RemoveChoice):
                    return out, plan                     # an internal employee, or a problem with the person / post: as for one org
                ops = tuple(("remove" if remove else "add", raw_phone, (g.name, *rest)) for g in orgs)
                return self.prepare_batch(ops, ctx, dry)
            group, post_text, bad = self._group_and_post_text(words)
            if bad:
                self.audit.log(event="not_found", detail=f"words={' '.join(words)[:60]}", **base)
                return bad, None
            if remove and not post_text.strip():
                return Outcome(INVALID, f"请写要移除的岗位（一次移除一个）。{USAGE_REMOVE}"), None
            if remove:
                loaded, bad = self._load_staff(raw_phone, base)
                if bad:
                    return bad, None
                staff, detail, phone = loaded
                who = f"员工ID {staff.user_no}（{staff.name or staff.name_masked}）"
                mine = next((d for d in _dtos(detail) if int(d["groupId"]) == group.group_id), None)
                if mine is None:
                    self.audit.log(event="noop", target_user_no=staff.user_no, detail=f"{group.name} not a member", **base)
                    return Outcome(NOOP, f"{who} 不在 {group.name} 里，无需移除。"), None
                post, cands, bad = self._find_held_post(group, post_text, set(mine["postList"]), who)
                if bad and bad.kind == NOTFOUND:                 # the person's own name may be in the text: "Latonya Smith owner"
                    stripped = self._without_name(post_text, detail.get("userName") or staff.name)
                    if stripped != post_text and stripped.strip():
                        post, cands, bad2 = self._find_held_post(group, stripped, set(mine["postList"]), who)
                        if not bad2:
                            bad = None
                if bad:
                    self.audit.log(event="noop" if bad.kind == NOOP else "not_found", target_user_no=staff.user_no,
                                   detail=f"post={post_text[:40]}", **base)
                    return bad, None
                if cands:                                       # several of his posts fit: let the requester pick
                    self.audit.log(event="prepared", target_user_no=staff.user_no,
                                   detail=f"{group.name} choose among {[n for _, n in cands]}", **base)
                    return Outcome(CONFIRM, f"{group.name} · 请选择"), RemoveChoice(staff, group, tuple(cands), phone, post_text)
            else:
                post, bad = self._find_post(group, post_text)
                loaded = None
                if bad and bad.kind == NOTFOUND:                 # the person's own name may be in the text: "Latonya Smith owner"
                    loaded, lbad = self._load_staff(raw_phone, base)
                    if loaded:
                        stripped = self._without_name(post_text, loaded[1].get("userName") or loaded[0].name)
                        if stripped != post_text and stripped.strip():
                            post2, bad2 = self._find_post(group, stripped)
                            if not bad2:
                                post, bad, post_text = post2, None, stripped
                if bad:
                    segs = self._segment_posts(group, post_text)
                    if len(segs) >= 2:                     # "add driver DSP manager DSP owner GAD-NEL": several whole post names in a row
                        return self.prepare_multi(raw_phone, (group.name,), tuple(("add", (n,)) for n in segs), ctx, dry)
                    self.audit.log(event="not_found", detail=f"post={post_text[:40]}", **base)
                    return bad, None
                if loaded is None:
                    loaded, bad = self._load_staff(raw_phone, base)
                    if bad:
                        return bad, None
                staff, detail, phone = loaded
            plan, bad = (self._plan_remove if remove else self._plan)(detail, staff, group, post, phone)
            if bad:
                self.audit.log(event="noop" if bad.kind == NOOP else "refused", target_user_no=staff.user_no,
                               detail=f"{group.name}/{post[1]}", **base)
                return bad, None
        except DmsAuthError as e:
            return self._auth(e, base), None
        except DmsError as e:
            log.exception("DMS error")
            self.audit.log(event="dms_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e)), None
        if plan.kind in ("transfer", "remove_post"):                 # he loses a 车队 / 岗位: copy his tasks, warn on the card
            plan = replace(plan, task_line=self._task_line(detail, "转车队" if plan.kind == "transfer" else "移除岗位"))
        self.audit.log(event="prepared", target_user_no=staff.user_no,
                       detail=f"{group.name}/{post[1]} {plan.kind}", **base)
        return Outcome(CONFIRM, f"{group.name} · {post[1]}"), plan

    def _auth(self, e: Exception, base: dict) -> Outcome:
        self.audit.log(event="auth_error", detail=str(e), **base)
        return Outcome(ESCALATE, "DMS 登录已失效，已通知管理员，请稍后再试。", f"DMS token 失效/无权限：{e}\n{TOKEN_HELP}")

    # ------------------------------------------------------------------ several changes in one go
    def _apply_ops(self, detail: dict, staff: Staff, group: Group, adds: list[tuple[int, str]],
                   removes: list[tuple[int, str]], phone: str, skipped: list[str] | None = None
                   ) -> tuple["MultiPlan | None", Outcome | None]:
        """Work out the final post list of one organisation after all adds and removes, in memory, and refuse anything
        that would leave it in a state we have not seen DMS accept (no posts left, a second 车队)."""
        dtos = _dtos(detail)
        mine = next((d for d in dtos if int(d["groupId"]) == group.group_id), None)
        who = f"员工ID {staff.user_no}（{staff.name or staff.name_masked}）"
        clash = {p for p, _ in adds} & {p for p, _ in removes}
        if clash:
            names = "、".join(n for p, n in adds if p in clash)
            return None, Outcome(INVALID, f"岗位「{names}」同时被添加和移除，请检查。")
        if removes and mine is None:
            return None, Outcome(INVALID, f"{who} 不在 {group.name} 里，没有岗位可以移除。")
        have = list(mine["postList"]) if mine else []
        notes, do_add, do_rm = list(skipped or []), [], []
        for pid, name in adds:
            (notes.append(f"已有岗位「{name}」，跳过添加") if pid in have else do_add.append((pid, name)))
        for pid, name in removes:
            (notes.append(f"没有岗位「{name}」，跳过移除") if pid not in have else do_rm.append((pid, name)))
        if not do_add and not do_rm:
            return None, Outcome(NOOP, f"{who} 在 {group.name} 里无需修改：{'；'.join(notes)}。")
        final = [p for p in have if p not in {p for p, _ in do_rm}] + [p for p, _ in do_add]
        if not final:
            return None, Outcome(INVALID, f"{who} 在 {group.name} 里移除这些岗位后就没有任何岗位了，这种情况没有验证过，机器人不处理。"
                                          "请在同一条指令里同时写上要添加的新岗位。")
        if mine is None:                                       # joining a new organisation
            conf, new_sup = self._supplier_conflicts(dtos, group)
            if conf:
                held = "、".join(f"{n}（{sp}）" for _, n, sp in conf)
                return None, Outcome(INVALID, f"{who} 现在挂在 {held}，和 {group.name}（{new_sup}）不是同一供应商，DMS 不允许直接加入。"
                                              f"需要转移请单独发：添加 <手机号> {group.name} <岗位>，会出转移确认卡。")
            mine = {"groupId": group.group_id, "postList": []}
            dtos.append(mine)
        mine["postList"] = final
        return MultiPlan(staff, group, tuple(do_add), tuple(do_rm), tuple(notes), tuple(dtos), phone), None

    def _split_ops(self, shared: tuple[str, ...], ops: tuple[tuple[str, tuple[str, ...]], ...]
                   ) -> tuple[Group | None, list[list[str]], Outcome | None]:
        """The organisation (found anywhere in the words) and each operation's remaining words."""
        lists = [list(shared)] + [list(w) for _, w in ops]
        group, pos, bad = self._lookup_group(lists)
        if bad:
            return None, [], bad
        del lists[pos[0]][pos[1]]                              # the organisation word is not part of any post name
        if lists[0]:                                           # words before the first action word that are not the organisation
            return None, [], Outcome(INVALID, f"没看懂「{' '.join(lists[0])}」，岗位名请写在「添加」或「移除」后面。")
        return group, lists[1:], None

    def _resolve_posts(self, group: Group, ops: tuple[tuple[str, tuple[str, ...]], ...], words: list[list[str]],
                       have: set[int], who: str
                       ) -> tuple[list[tuple[int, str]], list[tuple[int, str]], list[str], Outcome | None]:
        """Adds are matched against the organisation's posts; removals against the posts he already has. A removal he
        has nothing to match is skipped with a note (the other changes still go ahead); anything else stops the command."""
        adds: list[tuple[int, str]] = []
        removes: list[tuple[int, str]] = []
        notes: list[str] = []
        for (kind, _), ws in zip(ops, words):
            text = " ".join(ws)
            if kind == "add":
                post, bad = self._find_post(group, text)
            else:
                post, cands, bad = self._find_held_post(group, text, have, who)
                if cands:
                    bad = Outcome(INVALID, f"{who} 在 {group.name} 里有多个含「{text}」的岗位：{'、'.join(n for _, n in cands)}，"
                                           "一条里同时改多个岗位时请写完整名称。")
            if bad and kind == "remove" and bad.kind == NOOP:
                notes.append(f"没有名字含「{text}」的岗位，跳过移除")
                continue
            if bad:
                return [], [], [], bad
            (adds if kind == "add" else removes).append(post)
        return adds, removes, notes, None

    def prepare_multi(self, raw_phone: str, shared: tuple[str, ...], ops: tuple[tuple[str, tuple[str, ...]], ...],
                      ctx: Ctx, dry: bool = False) -> tuple[Outcome, "MultiPlan | None"]:
        dry = dry or self.dry_run
        base = self._base(ctx, dry)
        if not ops:
            return Outcome(INVALID, USAGE), None
        try:
            group, op_words, bad = self._split_ops(shared, ops)
            if bad:
                self.audit.log(event="not_found", detail=f"multi words={' '.join(shared + tuple(w for _, ws in ops for w in ws))[:60]}", **base)
                return bad, None
            loaded, bad = self._load_staff(raw_phone, base)
            if bad:
                return bad, None
            staff, detail, phone = loaded
            who = f"员工ID {staff.user_no}（{staff.name or staff.name_masked}）"
            mine = next((d for d in _dtos(detail) if int(d["groupId"]) == group.group_id), None)
            if mine is None and any(k == "remove" for k, _ in ops):
                return Outcome(INVALID, f"{who} 不在 {group.name} 里，没有岗位可以移除。"), None
            adds, removes, skipped, bad = self._resolve_posts(group, ops, op_words,
                                                              set(mine["postList"]) if mine else set(), who)
            if bad:
                self.audit.log(event="noop" if bad.kind == NOOP else "not_found", target_user_no=staff.user_no,
                               detail=f"multi {group.name}", **base)
                return bad, None
            plan, bad = self._apply_ops(detail, staff, group, adds, removes, phone, skipped)
            if bad:
                self.audit.log(event="noop" if bad.kind == NOOP else "refused", target_user_no=staff.user_no,
                               detail=f"{group.name} multi", **base)
                return bad, None
        except DmsAuthError as e:
            return self._auth(e, base), None
        except DmsError as e:
            log.exception("DMS error")
            self.audit.log(event="dms_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e)), None
        self.audit.log(event="prepared", target_user_no=staff.user_no,
                       detail=f"{group.name} +{[n for _, n in plan.adds]} -{[n for _, n in plan.removes]}", **base)
        return Outcome(CONFIRM, f"{group.name} · {_describe_multi(plan)}"), plan

    @per_user
    def execute_multi(self, user_id_str: str, group_id: int, add_ids: list[int], rm_ids: list[int], phone: str,
                      dry: bool, ctx: Ctx) -> Outcome:
        dry = dry or self.dry_run
        base = self._base(ctx, dry, phone=phone)
        user_no = ""
        try:
            group = next((g for g in self.dms.list_groups() if g.group_id == group_id), None)
            names = {p: n for p, n, _c in self.dms.group_posts(group_id)} if group else {}
            if not group or any(p not in names for p in add_ids + rm_ids):
                return Outcome(NOTFOUND, "组织或岗位已不存在，或你无权分配其中某个岗位，请重新发起。")
            detail = self.dms.get_detail(user_id_str)
            user_no = str(detail.get("userNo", ""))
            if not same_phone(detail.get("phoneNumber", ""), phone) or str(detail.get("status", "")) != ACTIVE:
                self.audit.log(event="escalate", target_user_no=user_no, detail="detail changed since card", **base)
                return Outcome(ESCALATE, "员工信息与确认时不一致（手机号或在职状态变了），已转人工处理。",
                               f"员工ID {user_no}：确认后员工详情的手机号或状态变化")
            staff = Staff("external", user_id_str, user_no, detail.get("userName") or "", "", "", "", str(detail.get("status", "")))
            plan, bad = self._apply_ops(detail, staff, group, [(p, names[p]) for p in add_ids],
                                        [(p, names[p]) for p in rm_ids], phone)
            if bad:
                self.audit.log(event="noop" if bad.kind == NOOP else "refused", target_user_no=user_no,
                               detail=f"{group.name} multi", **base)
                return bad
            what = f"{group.name} +{[n for _, n in plan.adds]} -{[n for _, n in plan.removes]}"
            if dry:
                self.audit.log(event="dry_run", target_user_no=user_no, detail=what, **base)
                return Outcome(DRY, f"[试运行] 员工ID {user_no} 将在 {group.name} 里{_describe_multi(plan)}，未写入 DMS。")
            bad = self._backup_tasks(ctx, user_id_str, detail, what, plan.dtos, base)
            if bad:
                return bad
            self.audit.log(event="attempt", target_user_no=user_no, detail=what, **base)        # log BEFORE writing
            after = self._save(ctx, user_id_str, detail, what,
                               lambda: self.dms.update_external_groups(detail, list(plan.dtos)))
            mine = next((g for g in after.get("baseUserGroupsInfoVOS") or [] if int(g["groupId"]) == group_id), None)
            got = set(mine.get("postList") or []) if mine else set()
            if not (mine and {p for p, _ in plan.adds} <= got and not ({p for p, _ in plan.removes} & got)):
                reason = "保存后员工详情里的岗位与预期不符"
                self.audit.log(event="verify_failed", target_user_no=user_no, detail=reason, **base)
                return Outcome(ESCALATE, f"员工ID {user_no} 修改未生效，已转人工处理。", reason)
            self.audit.log(event="ok", target_user_no=user_no, detail=what, **base)
            skipped = f"\n（{'；'.join(plan.notes)}）" if plan.notes else ""
            return Outcome(DONE, f"员工ID {user_no}（{plan.staff.name or plan.staff.name_masked}）已在 {group.name} 里{_describe_multi(plan)}。"
                                 f"{skipped}\n\n该员工目前的组织/岗位：\n{self._current(after, {group.group_id: "本次修改"})}")
        except DmsAuthError as e:
            return self._auth(e, base)
        except DmsError as e:
            self.audit.log(event="dms_error", target_user_no=user_no, detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e))
        except Exception as e:  # noqa: BLE001 - must reach the owner
            log.exception("unhandled error")
            try:
                self.audit.log(event="error", target_user_no=user_no, detail=repr(e), **base)
            except Exception:  # noqa: BLE001
                log.exception("audit also failed")
            return Outcome(ESCALATE, "机器人内部错误，已转人工处理。", repr(e))

    # ------------------------------------------------------------------ 换车队: old 车队 -> new 车队, same posts
    def _swap_plan(self, detail: dict, staff: Staff, new: Group, old: Group, phone: str
                   ) -> tuple["SwapPlan | None", Outcome | None]:
        who = f"员工ID {staff.user_no}（{staff.name or staff.name_masked}）"
        dtos = _dtos(detail)
        mine_old = next((d for d in dtos if int(d["groupId"]) == old.group_id), None)
        if mine_old is None or not mine_old["postList"]:
            return None, Outcome(INVALID, f"{who} 现在不在 {old.name} 里，没有可以换的。")
        old_names = {p: n for p, n, _c in self.dms.group_posts(old.group_id)}
        allowed = {p: n for p, n, _c in self.dms.group_posts(new.group_id)}
        missing = [old_names.get(p, f"岗位#{p}") for p in mine_old["postList"] if p not in allowed]
        if missing:
            return None, Outcome(INVALID, f"{new.name} 里不能分配这些岗位：{'、'.join(missing)}。机器人不替你改岗位，"
                                          f"请用「添加 <手机号> {new.name} <岗位>」自己选岗位，或找 IT。")
        posts = tuple((p, old_names.get(p) or allowed[p]) for p in mine_old["postList"])
        rest = [d for d in dtos if int(d["groupId"]) != old.group_id]
        conf, new_sup = self._supplier_conflicts(rest, new)
        if conf:
            held = "、".join(f"{n}（{sp}）" for _, n, sp in conf)
            drop_names = "、".join([old.name] + [n for _, n, _s in conf])
            post_words = " ".join(old_names.get(p, "") for p in mine_old["postList"][:1])
            return None, Outcome(INVALID, f"{who} 除了 {old.name} 还挂着 {held}，和 {new.name}（{new_sup}）不是同一供应商，"
                                          f"一个人只能在同一供应商的车队里，所以不能直接换。要整体转过去，请用：添加 <手机号> {new.name} {post_words or '<岗位>'}"
                                          f"（跨供应商转车队，会弹确认卡，写明他将退出 {drop_names}，点确认才执行）。")
        mine_new = next((d for d in rest if int(d["groupId"]) == new.group_id), None)
        if mine_new is not None:
            mine_new["postList"] = list(dict.fromkeys([*mine_new["postList"], *mine_old["postList"]]))
        else:
            rest.append({"groupId": new.group_id, "postList": list(mine_old["postList"])})
        old_sup = ""
        lookup = getattr(self.dms, "group_suppliers", None)
        if lookup is not None:
            try:
                got = lookup([old.name])
                old_sup = got.get(old.name.casefold(), ("", ""))[1]
            except Exception:  # noqa: BLE001 - display only
                log.exception("supplier lookup failed")
        return SwapPlan(staff, new, old, posts, tuple(rest), phone, old_sup, new_sup), None

    def _task_line(self, detail: dict, what: str) -> str:
        """The confirm card's task warning (a count only; the copy is made when the requester confirms)."""
        if not self.tasks:
            return ""
        return self.tasks.preview(what, int(detail.get("userId") or 0))[0]

    def _post_names(self, g: Group, pids) -> list[str]:
        try:
            names = {p: n for p, n, _c in self.dms.group_posts(g.group_id)}
        except Exception:  # noqa: BLE001 - display only
            log.exception("post names lookup failed")
            names = {}
        return [names.get(p, f"岗位#{p}") for p in pids]

    def prepare_swap(self, raw_phone: str, words: tuple[str, ...], ctx: Ctx, dry: bool = False
                     ) -> tuple[Outcome, "SwapPlan | None"]:
        dry = dry or self.dry_run
        base = self._base(ctx, dry)
        if not words:
            return Outcome(INVALID, USAGE_SWAP), None
        try:
            words = self._fuse(words)
            groups = self.dms.list_groups()
            by_name = {_norm(g.name): g for g in groups}
            found: list[Group] = []
            left: list[str] = []
            for w in words:
                g = by_name.get(_norm(w)) or by_name.get(_org_key(w))
                (found.append(g) if g and g not in found else left.append(w) if not g else None)
            if not found:
                _g, _pos, bad = self._lookup_group([list(words)])
                self.audit.log(event="not_found", detail=f"swap words={' '.join(words)[:60]}", **base)
                if bad and bad.kind == NOTFOUND:
                    fleets = {g.name for g in groups if g.type == 2}
                    near = [n for n in self._near_names([list(words)], groups, by_name) if n in fleets][:MAX_SUGGEST]
                    if near:
                        return FleetSuggest(NOTFOUND, bad.text, options=tuple(near), word=words[0] if len(words) == 1 else
                                            next((w for w in words if "-" in w), words[0])), None
                return bad or Outcome(NOTFOUND, USAGE_SWAP), None
            if len(found) > 2:
                return Outcome(INVALID, f"没看懂「{'、'.join(g.name for g in found)}」。{USAGE_SWAP}"), None
            loaded, bad = self._load_staff(raw_phone, base)
            if bad:
                return bad, None
            staff, detail, phone = loaded
            who = f"员工ID {staff.user_no}（{staff.name or staff.name_masked}）"
            by_id = {g.group_id: g for g in groups}
            holds = [by_id[int(d["groupId"])] for d in _dtos(detail)
                     if int(d["groupId"]) in by_id and by_id[int(d["groupId"])].type == 2]
            if len(found) == 2:                                 # both named: the one he is in now is the old one
                olds = [g for g in found if g in holds]
                if len(olds) != 1:
                    return Outcome(INVALID, f"{who} 现在{'同时在这两个车队里' if olds else '不在写的这两个车队里'}，没法判断从哪个换到哪个。"
                                            f"他现在的车队：{'、'.join(g.name for g in holds) or '无'}。"), None
                old = olds[0]
                new = next(g for g in found if g is not old)
            else:
                new = found[0]
                olds = [g for g in holds if g.group_id != new.group_id]
                if not olds and any(g.group_id == new.group_id for g in holds):
                    self.audit.log(event="noop", target_user_no=staff.user_no, detail=f"swap: already in {new.name}", **base)
                    return Outcome(NOOP, f"{who} 现在就在 {new.name} 里（没有挂在别的车队），不用换。"), None
                if not olds:
                    return Outcome(INVALID, f"{who} 现在不在任何别的车队里，没有可以换的。要加入 {new.name} 请用：添加 <手机号> {new.name} <岗位>。"), None
                if len(olds) > 1:
                    names = {int(d["groupId"]): d for d in _dtos(detail)}
                    opts = tuple((g, tuple(self._post_names(g, names[g.group_id]["postList"]))) for g in olds)
                    return SwapChoice(INVALID, f"{who} 现在挂在多个车队：{'、'.join(g.name for g in olds)}。请把要换掉的那个也写上，"
                                               f"例如：换车队 <手机号> {olds[0].name} {new.name}",
                                      options=opts, staff=staff, new=new), None
                old = olds[0]
            if new.type == 3:
                return Outcome(INVALID, f"{new.name} 是站点，换车队只能换到车队。"), None
            plan, bad = self._swap_plan(detail, staff, new, old, phone)
            if bad:
                self.audit.log(event="refused", target_user_no=staff.user_no, detail=f"swap {old.name}->{new.name}", **base)
                return bad, None
            # words that are not a 车队: fine when they only name the posts he carries over ("transfer to X driver"); else say so
            unknown = [w for w in left if not any(_norm(w) in _norm(n) for _, n in plan.posts)]
            if unknown:
                return Outcome(INVALID, f"没看懂「{' '.join(unknown)}」。{USAGE_SWAP}"), None
        except DmsAuthError as e:
            return self._auth(e, base), None
        except DmsError as e:
            log.exception("DMS error")
            self.audit.log(event="dms_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e)), None
        plan = replace(plan, task_line=self._task_line(detail, "换车队"))
        self.audit.log(event="prepared", target_user_no=staff.user_no, detail=f"swap {old.name}->{new.name}", **base)
        return Outcome(CONFIRM, f"{old.name} → {new.name}"), plan

    @per_user
    def prepare_swap_batch(self, phones: tuple[str, ...], words: tuple[str, ...], ctx: Ctx,
                           dry: bool = False) -> tuple[Outcome, "SwapBatchPlan | None"]:
        """`转 BNA-ROL <号码> <号码> …`: the same new 车队 for every number. Each person is checked exactly like a single 换车队;
        the ones that cannot be moved are listed with the reason, the others go on ONE confirm card."""
        phones = tuple(dict.fromkeys(phones))
        if len(phones) > MAX_SWAP_BATCH:
            return Outcome(INVALID, f"一次最多 {MAX_SWAP_BATCH} 个号码，你给了 {len(phones)} 个，请分批。"), None
        plans, problems = [], []
        results = run_all(phones, lambda ph: self.prepare_swap(ph, words, ctx, dry),           # a few people at a time
                          stop=lambda r: r[0].kind == ESCALATE and "登录已失效" in r[0].text)
        for ph, res in zip(phones, results):
            if res is SKIPPED:
                continue
            out, plan = res
            if out.kind == CONFIRM and isinstance(plan, SwapPlan):
                plans.append(plan)
            elif out.kind == NOOP:
                problems.append(f"{ph}：{out.text.splitlines()[0]}")
            else:
                if out.kind == ESCALATE and "登录已失效" in out.text:
                    return out, None
                if isinstance(out, (FleetSuggest, SwapChoice)):          # needs a choice: send that one on its own
                    problems.append(f"{ph}：需要你选一下（车队名不明确，或他挂着多个车队），请单独发这一个")
                else:
                    problems.append(f"{ph}：{out.text.splitlines()[0] if out.text else '不能处理'}")
        if not plans:
            return Outcome(INVALID, "没有可以换车队的人：\n" + "\n".join(f"· {x}" for x in problems)), None
        return Outcome(CONFIRM, f"{len(plans)} 人 → {plans[0].new_group.name}"), SwapBatchPlan(tuple(plans), tuple(problems))

    def execute_swap_batch(self, items, dry: bool, ctx: Ctx, progress=None) -> Outcome:
        """`items`: (user_id_str, new_gid, old_gid, post_ids, phone) from the card. Each goes through execute_swap (re-read,
        re-check, snapshot, write, verify): one failing does not stop the others, DMS trouble does."""
        items = list(items)[:MAX_SWAP_BATCH]
        done, failed, skipped, notes = [], [], [], []
        tick = progress or (lambda *_a: None)
        stop = False
        def one(it):
            uid, gid, oid, pids, phone = it
            return self.execute_swap(str(uid), int(gid), int(oid), [int(x) for x in pids], str(phone), dry, ctx)

        def progress_now(_n, res):
            fin = [r for r in res if r is not SKIPPED]
            ok = sum(1 for r in fin if r.kind in (DONE, DRY, NOOP))
            tick(ok, len(fin) - ok, len(items), "·")
        results = run_all(items, one, WRITE_WORKERS, stop=lambda o: o.kind == ESCALATE and o.text.startswith(_STOP), on_done=progress_now)
        for it, out in zip(items, results):
            if out is SKIPPED:
                skipped.append(str(it[4]))
                continue
            line = out.text.replace("\n", " ")
            if out.kind in (DONE, DRY, NOOP):
                done.append(line)
            else:
                failed.append(line)
                if out.owner_note:
                    notes.append(out.owner_note)
        tick(len(done), len(failed) + len(skipped), len(items), "")
        head = f"批量换车队：成功 {len(done)} 人" + (f"，失败 {len(failed)} 人" if failed else "") + (f"，未处理 {len(skipped)} 人" if skipped else "") + "。"
        lines = [head] + [f"✅ {x}" for x in done] + [f"⚠️ {x}" for x in failed] + [f"⏸ {x}：没有处理（前面 DMS 出了问题），请稍后重发" for x in skipped]
        if done and not dry:
            lines.append("每个人都可以单独撤回：发「撤回 <手机号>」。")
        text = "\n".join(lines)
        return Outcome(ESCALATE, text, "\n".join(notes) or "批量换车队有失败") if (failed or skipped) else Outcome(DONE, text)

    def execute_swap(self, user_id_str: str, new_gid: int, old_gid: int, pids: list[int], phone: str, dry: bool,
                     ctx: Ctx) -> Outcome:
        dry = dry or self.dry_run
        base = self._base(ctx, dry, phone=phone)
        user_no = ""
        try:
            by_id = {g.group_id: g for g in self.dms.list_groups()}
            new, old = by_id.get(new_gid), by_id.get(old_gid)
            if not (new and old):
                return Outcome(NOTFOUND, "车队已不存在，请重新发起。")
            detail = self.dms.get_detail(user_id_str)
            user_no = str(detail.get("userNo", ""))
            if not same_phone(detail.get("phoneNumber", ""), phone) or str(detail.get("status", "")) != ACTIVE:
                self.audit.log(event="escalate", target_user_no=user_no, detail="detail changed since card", **base)
                return Outcome(ESCALATE, "员工信息与确认时不一致（手机号或在职状态变了），已转人工处理。",
                               f"员工ID {user_no}：确认后员工详情的手机号或状态变化")
            staff = Staff("external", user_id_str, user_no, detail.get("userName") or "", "", "", "", str(detail.get("status", "")))
            plan, bad = self._swap_plan(detail, staff, new, old, phone)
            if bad:
                self.audit.log(event="refused", target_user_no=user_no, detail=f"swap {old.name}->{new.name}", **base)
                return bad
            if {p for p, _ in plan.posts} != {int(x) for x in pids}:      # his posts must be what the card showed
                self.audit.log(event="refused", target_user_no=user_no, detail="swap posts differ from card", **base)
                return Outcome(INVALID, "该员工的岗位与确认时不一致，没有做任何修改，请重新发起。")
            what = f"swap {old.name}->{new.name} posts={[n for _, n in plan.posts]}"
            if dry:
                self.audit.log(event="dry_run", target_user_no=user_no, detail=what, **base)
                return Outcome(DRY, f"[试运行] 员工ID {user_no} 将从 {old.name} 换到 {new.name}，岗位不变，未写入 DMS。")
            bad = self._backup_tasks(ctx, user_id_str, detail, what, plan.dtos, base)
            if bad:
                return bad
            self.audit.log(event="attempt", target_user_no=user_no, detail=what, **base)       # log BEFORE writing
            after = self._save(ctx, user_id_str, detail, what,
                               lambda: self.dms.update_external_groups(detail, list(plan.dtos)))
            vos = {int(g["groupId"]): set(g.get("postList") or []) for g in after.get("baseUserGroupsInfoVOS") or []}
            if not ({p for p, _ in plan.posts} <= vos.get(new_gid, set()) and old_gid not in vos):
                reason = "保存后员工详情里的车队/岗位与预期不符"
                self.audit.log(event="verify_failed", target_user_no=user_no, detail=reason, **base)
                return Outcome(ESCALATE, f"员工ID {user_no} 换车队未生效，已转人工处理。", reason)
            self.audit.log(event="ok", target_user_no=user_no, detail=what, **base)
            return Outcome(DONE, f"员工ID {user_no}（{plan.staff.name or plan.staff.name_masked}）已从 {old.name} 换到 {new.name}，"
                                 f"岗位不变（{'、'.join(n for _, n in plan.posts)}）。\n\n该员工目前的组织/岗位：\n{self._current(after, {new_gid: "本次换入"})}")
        except DmsAuthError as e:
            return self._auth(e, base)
        except DmsError as e:
            self.audit.log(event="dms_error", target_user_no=user_no, detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e))
        except Exception as e:  # noqa: BLE001 - must reach the owner
            log.exception("unhandled error")
            try:
                self.audit.log(event="error", target_user_no=user_no, detail=repr(e), **base)
            except Exception:  # noqa: BLE001
                log.exception("audit also failed")
            return Outcome(ESCALATE, "机器人内部错误，已转人工处理。", repr(e))

    def _current(self, detail: dict, marks: dict[int, str] | None = None) -> str:
        """What the person belongs to right now: one line per organisation with its post names. `marks`: groupId -> a label for
        the line this change touched, shown as a pointer (👉 ... ← label) so the new row is found at a glance.
        Never raises: the change is already saved, a failed read-back only shortens the message."""
        try:
            list_groups = getattr(self.dms, "list_groups_cached", self.dms.list_groups)
            group_posts = getattr(self.dms, "group_posts_cached", self.dms.group_posts)
            by_id = {g.group_id: g for g in list_groups()}
            vos = detail.get("baseUserGroupsInfoVOS") or []

            def names_of(gid: int) -> dict:
                try:
                    return {p: n for p, n, _c in group_posts(gid)}
                except DmsError:
                    return {}
            gids = [int(g["groupId"]) for g in vos]
            if len(gids) > 1:                                  # a few at a time: DMS answers 请求频繁 when hammered
                with ThreadPoolExecutor(max_workers=4) as ex:
                    all_names = dict(zip(gids, ex.map(names_of, gids)))
            else:
                all_names = {gid: names_of(gid) for gid in gids}
            lines = []
            for g in vos:
                gid = int(g["groupId"])
                grp, names = by_id.get(gid), all_names.get(gid, {})
                posts = "、".join(names.get(p, f"岗位#{p}") for p in g.get("postList") or []) or "无岗位"
                line = f"{KIND.get(grp.type, '组织') if grp else '组织'} {grp.name if grp else gid}：{posts}"
                lines.append(f"👉 **{line}**　← {marks[gid]}" if marks and gid in marks else f"· {line}")
            return "\n".join(lines) or "（没有组织）"
        except Exception:  # noqa: BLE001
            log.exception("could not render current assignments")
            return "（读取失败，请到 DMS 页面查看）"

    # ------------------------------------------------------------------ step 2
    @per_user
    def execute(self, user_id_str: str, group_id: int, post_id: int, phone: str, dry: bool, ctx: Ctx,
                remove: bool = False, drop: tuple[int, ...] = ()) -> Outcome:
        dry = dry or self.dry_run
        base = self._base(ctx, dry, phone=phone)
        user_no = ""
        try:
            group = next((g for g in self.dms.list_groups() if g.group_id == group_id), None)
            post = next(((p, n) for p, n, _c in self.dms.group_posts(group_id) if p == post_id), None) if group else None
            if not (group and post):
                return Outcome(NOTFOUND, "组织或岗位已不存在，或你无权分配该岗位，请重新发起。")
            detail = self.dms.get_detail(user_id_str)
            user_no = str(detail.get("userNo", ""))
            if not same_phone(detail.get("phoneNumber", ""), phone) or str(detail.get("status", "")) != ACTIVE:
                self.audit.log(event="escalate", target_user_no=user_no, detail="detail changed since card", **base)
                return Outcome(ESCALATE, "员工信息与确认时不一致（手机号或在职状态变了），已转人工处理。",
                               f"员工ID {user_no}：确认后员工详情的手机号或状态变化")
            staff = Staff("external", user_id_str, user_no, detail.get("userName") or "", "", "", "",
                          str(detail.get("status", "")))
            plan, bad = (self._plan_remove if remove else self._plan)(detail, staff, group, post, phone)
            if bad:
                self.audit.log(event="noop" if bad.kind == NOOP else "refused", target_user_no=user_no,
                               detail=f"{group.name}/{post[1]}", **base)
                return bad
            if {c[0] for c in plan.drop} != {int(x) for x in drop}:     # what is dropped must be what the card showed
                self.audit.log(event="refused", target_user_no=user_no, detail=f"{group.name} transfer differs from card", **base)
                return Outcome(INVALID, f"该员工的车队情况与确认时不一致（现在{'需要转移' if plan.drop else '不需要转移'}），"
                                        "没有做任何修改，请重新发起。")
            what = f"{group.name}/{post[1]} {plan.kind}" + (f" drop={[c[1] for c in plan.drop]}" if plan.drop else "")
            if dry:
                self.audit.log(event="dry_run", target_user_no=user_no, detail=what, **base)
                return Outcome(DRY, f"[试运行] 员工ID {user_no} 将{_describe(plan)}，未写入 DMS。")
            bad = self._backup_tasks(ctx, user_id_str, detail, what, plan.dtos, base)
            if bad:
                return bad
            self.audit.log(event="attempt", target_user_no=user_no, detail=what, **base)   # log BEFORE writing
            after = self._save(ctx, user_id_str, detail, what,
                               lambda: self.dms.update_external_groups(detail, list(plan.dtos)))
            mine = next((g for g in after.get("baseUserGroupsInfoVOS") or [] if int(g["groupId"]) == group_id), None)
            ok = {"add_group": mine is not None and post_id in (mine.get("postList") or []),
                  "add_post": mine is not None and post_id in (mine.get("postList") or []),
                  "transfer": mine is not None and post_id in (mine.get("postList") or []) and not (
                      {c[0] for c in plan.drop} & {int(g["groupId"]) for g in after.get("baseUserGroupsInfoVOS") or []}),
                  "remove_post": mine is not None and post_id not in (mine.get("postList") or [])}[plan.kind]
            if not ok:
                reason = "保存后员工详情里的组织/岗位与预期不符"
                self.audit.log(event="verify_failed", target_user_no=user_no, detail=reason, **base)
                return Outcome(ESCALATE, f"员工ID {user_no} 修改未生效，已转人工处理。", reason)
            self.audit.log(event="ok", target_user_no=user_no, detail=what, **base)
            return Outcome(DONE, f"员工ID {user_no}（{plan.staff.name or plan.staff.name_masked}）已{_describe(plan, done=True)}。\n\n"
                                 f"该员工目前的组织/岗位：\n{self._current(after, {group_id: _MARK[plan.kind](post[1])})}")
        except DmsAuthError as e:
            return self._auth(e, base)
        except DmsError as e:
            self.audit.log(event="dms_error", target_user_no=user_no, detail=str(e), **base)
            if "供应商" in (e.msg or ""):               # DMS's own one-车队 rule: the requester can act on it
                return Outcome(INVALID, f"DMS 拒绝：{e.msg}。这个人已属于另一个车队，不能再加。")
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e))
        except Exception as e:  # noqa: BLE001 - must reach the owner
            log.exception("unhandled error")
            try:
                self.audit.log(event="error", target_user_no=user_no, detail=repr(e), **base)
            except Exception:  # noqa: BLE001
                log.exception("audit also failed")
            return Outcome(ESCALATE, "机器人内部错误，已转人工处理。", repr(e))


def _describe(plan: Plan, done: bool = False) -> str:
    g = f"{KIND.get(plan.group.type, '组织')} {plan.group.name}"
    if plan.kind == "add_group":
        return f"加入 {g}，岗位「{plan.post_name}」"
    if plan.kind == "transfer":
        return f"转到 {g}（供应商 {plan.new_supplier}），退出原车队 {'、'.join(n for _, n, _s in plan.drop)}，岗位「{plan.post_name}」"
    if plan.kind == "remove_post":
        return f"从 {g} 里移除岗位「{plan.post_name}」"
    return f"在 {g} 里追加岗位「{plan.post_name}」"


def _confirm_card(plan: Plan, ctx: Ctx, dry: bool, nonce: str) -> dict:
    s = plan.staff
    body = (f"**员工**：{s.name or s.name_masked}（员工ID {s.user_no}，外部员工）\n**手机**：{s.phone or plan.phone}\n"
            f"**现有组织**：{s.group_names or '-'}\n**现有岗位**：{s.post_name or '-'}\n\n"
            f"**将{_describe(plan)}**")
    if plan.task_line:
        body += "\n\n" + plan.task_line
    tail = "确认后写入 DMS。"
    if plan.remove:
        tail = "移除后该员工将失去这个岗位对应的权限，请核对无误再确认。\n" + tail
    if dry:
        tail = "**【试运行】点确认只预览，不会写入 DMS。**\n" + tail
    return {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "移除岗位" if plan.remove else "添加组织 / 岗位"},
                       "template": "red" if plan.remove else "orange"},
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": f"{body}\n\n{tail}"}},
                {"tag": "action", "actions": [{
                    "tag": "button", "type": "danger",
                    "text": {"tag": "plain_text", "content": "确认移除" if plan.remove else "确认添加"},
                    "value": {"act": "fleet_rm" if plan.remove else "fleet", "requester": ctx.requester,
                              "uid": s.user_id_str, "gid": plan.group.group_id, "pid": plan.post_id,
                              "phone": plan.phone, "dry": dry, "nonce": nonce, "rm": plan.remove}}]}]}


def confirm_card_batch(plan: BatchPlan, ctx: Ctx, dry: bool, nonce: str) -> dict:
    people = "\n".join((f"· 工号 {p.staff.job_number or p.staff.user_no}（内部员工 · {p.staff.name or p.staff.name_masked} · {p.phone}）：{_describe(p)}"
                        if p.staff.kind == "internal" else
                        f"· 员工ID {p.staff.user_no}（{p.staff.name or p.staff.name_masked} · {p.phone}）：{_describe(p)}") for p in plan.plans)
    removing = any(p.remove for p in plan.plans)
    body = f"**批量添加 / 移除岗位，共 {len(plan.plans)} 条：**\n{people}"
    if plan.problems:
        body += "\n\n**不会处理的（请核对）：**\n" + "\n".join(f"· {x}" for x in plan.problems)
    tail = "确认后逐条写入 DMS（每个人都存档）；每个人都可以单独发「撤回 <手机号>」改回。"
    if any(p.staff.kind == "internal" for p in plan.plans):
        tail += "\n内部员工的行**不能用「撤回」**，要改回请再发一条移除 / 添加。"
    if removing:
        tail = "含移除：被移除的人会失去对应岗位的权限，请核对无误再确认。\n" + tail
    if dry:
        tail = "**【试运行】点确认只预览，不会写入 DMS。**\n" + tail
    card = {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "批量添加 / 移除岗位"}, "template": "red" if removing else "orange"},
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": f"{body}\n\n{tail}"}},
                {"tag": "action", "actions": [{
                    "tag": "button", "type": "danger", "text": {"tag": "plain_text", "content": f"确认执行 {len(plan.plans)} 条"},
                    "value": {"act": "fleet_batch", "requester": ctx.requester, "dry": dry, "nonce": nonce,
                              "items": [[p.staff.user_id_str, p.group.group_id, p.post_id, p.phone, p.remove, p.staff.kind == "internal"]
                                        for p in plan.plans]}}]}]}
    return with_cancel(card, ctx.requester, "fleet_batch", nonce)


def _choice_card(plan: RemoveChoice, ctx: Ctx, dry: bool, nonce: str) -> dict:
    s, now = plan.staff, int(time.time())
    body = (f"**员工**：{s.name or s.name_masked}（员工ID {s.user_no}，外部员工）\n**手机**：{s.phone or plan.phone}\n"
            f"**{KIND.get(plan.group.type, '组织')} {plan.group.name}** 里有多个含「{plan.text}」的岗位，请选择要移除哪一个：")
    if dry:
        body += "\n**【试运行】点按钮只预览，不会写入 DMS。**"
    buttons = [{"tag": "button", "type": "danger", "text": {"tag": "plain_text", "content": f"移除 {name}"},
                "value": {"act": "fleet_rm", "requester": ctx.requester, "uid": s.user_id_str, "gid": plan.group.group_id,
                          "pid": pid, "phone": plan.phone, "dry": dry, "nonce": nonce, "rm": True, "ts": now}}
               for pid, name in plan.candidates]
    card = {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "移除岗位：请选择"}, "template": "red"},
            "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": body}},
                         {"tag": "action", "actions": buttons}]}
    return with_cancel(card, ctx.requester, "fleet_rm", nonce)


def _transfer_card(plan: Plan, ctx: Ctx, dry: bool, nonce: str) -> dict:
    s = plan.staff
    held = "\n".join(f"· {n}（供应商 {sp}）" for _, n, sp in plan.drop)
    body = (f"**员工**：{s.name or s.name_masked}（员工ID {s.user_no}，外部员工）\n**手机**：{s.phone or plan.phone}\n"
            f"**现有组织**：{s.group_names or '-'}\n\n"
            f"他现在挂在其他供应商的车队：\n{held}\n"
            f"和目标 **{plan.group.name}**（供应商 {plan.new_supplier}）不是同一供应商，DMS 不允许一个人跨供应商，**不能直接追加**。\n\n"
            f"⚠️ 转 = **退出上面 {len(plan.drop)} 个车队的全部授权**，加入 {plan.group.name}，岗位「{plan.post_name}」"
            "（其它同供应商车队和站点保留）。只想加权限、不想丢原车队，请点取消并联系 IT。")
    if plan.task_line:
        body += "\n\n" + plan.task_line
    if dry:
        body += "\n**【试运行】点确认只预览，不会写入 DMS。**"
    card = {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "跨供应商，需转移确认"}, "template": "red"},
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": body}},
                {"tag": "action", "actions": [{
                    "tag": "button", "type": "danger",
                    "text": {"tag": "plain_text", "content": f"转 · {plan.post_name}"},
                    "value": {"act": "fleet", "requester": ctx.requester, "uid": s.user_id_str, "gid": plan.group.group_id,
                              "pid": plan.post_id, "phone": plan.phone, "dry": dry, "nonce": nonce, "rm": False,
                              "drop": [c[0] for c in plan.drop]}}]}]}
    return with_cancel(card, ctx.requester, "fleet", nonce)


def _swap_card(plan: SwapPlan, ctx: Ctx, dry: bool, nonce: str) -> dict:
    s = plan.staff
    sup = (f"（供应商 {plan.old_supplier or '-'} → {plan.new_supplier or '-'}）"
           if plan.old_supplier or plan.new_supplier else "")
    body = (f"**员工**：{s.name or s.name_masked}（员工ID {s.user_no}，外部员工）\n**手机**：{s.phone or plan.phone}\n"
            f"**现有组织**：{s.group_names or '-'}\n\n"
            f"**将换车队**：{plan.old_group.name} → **{plan.new_group.name}**{sup}\n"
            f"**岗位保持不变**：{'、'.join(n for _, n in plan.posts)}\n\n"
            f"⚠️ 换完后他**不再属于 {plan.old_group.name}**，那边的全部授权会移除；其他车队和站点不动。")
    if plan.task_line:
        body += "\n\n" + plan.task_line
    if dry:
        body += "\n**【试运行】点确认只预览，不会写入 DMS。**"
    body += "\n确认后写入 DMS。"
    card = {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "换车队"}, "template": "orange"},
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": body}},
                {"tag": "action", "actions": [{
                    "tag": "button", "type": "danger", "text": {"tag": "plain_text", "content": "确认换车队"},
                    "value": {"act": "fleet_swap", "requester": ctx.requester, "uid": s.user_id_str,
                              "gid": plan.new_group.group_id, "oid": plan.old_group.group_id,
                              "pids": [p for p, _ in plan.posts], "phone": plan.phone, "dry": dry, "nonce": nonce}}]}]}
    return with_cancel(card, ctx.requester, "fleet_swap", nonce)


def swap_batch_card(plan: SwapBatchPlan, ctx: Ctx, dry: bool, nonce: str) -> dict:
    new = plan.plans[0].new_group
    rows = "\n".join(f"· {p.staff.name or p.staff.name_masked}（员工ID {p.staff.user_no}，{p.phone}）：{p.old_group.name} → {new.name}" for p in plan.plans)
    body = f"**将把 {len(plan.plans)} 人换到车队 {new.name}**（岗位各自保持不变）\n{rows}"
    if plan.problems:
        body += f"\n\n**不处理（{len(plan.problems)} 个）：**\n" + "\n".join(f"· {x}" for x in plan.problems[:15])
    tail = "⚠️ 换完后他们**不再属于原来的车队**，那边的授权会移除；其他车队和站点不动。每个人单独写入、单独核对，可以逐个撤回。"
    if dry:
        tail = "**【试运行】点确认只预览，不会写入 DMS。**\n" + tail
    card = {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "批量换车队"}, "template": "orange"},
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": body + "\n\n" + tail}},
                {"tag": "action", "actions": [{
                    "tag": "button", "type": "danger", "text": {"tag": "plain_text", "content": f"确认换车队（{len(plan.plans)} 人）"},
                    "value": {"act": "swap_batch", "requester": ctx.requester, "dry": dry, "nonce": nonce,
                              "items": [[p.staff.user_id_str, p.new_group.group_id, p.old_group.group_id, [x for x, _ in p.posts], p.phone] for p in plan.plans]}}]}]}
    return with_cancel(card, ctx.requester, "swap_batch", nonce)


def confirm_card(plan: "Plan | RemoveChoice | SwapPlan", ctx: Ctx, dry: bool, nonce: str) -> dict:
    if isinstance(plan, SwapPlan):
        return _swap_card(plan, ctx, dry, nonce)
    if isinstance(plan, RemoveChoice):
        return _choice_card(plan, ctx, dry, nonce)
    if plan.kind == "transfer":
        return _transfer_card(plan, ctx, dry, nonce)
    return with_cancel(_confirm_card(plan, ctx, dry, nonce), ctx.requester, "fleet_rm" if plan.remove else "fleet", nonce)


def _confirm_card_multi(plan: MultiPlan, ctx: Ctx, dry: bool, nonce: str) -> dict:
    s = plan.staff
    lines = [f"**员工**：{s.name or s.name_masked}（员工ID {s.user_no}，外部员工）", f"**手机**：{s.phone or plan.phone}",
             f"**现有组织**：{s.group_names or '-'}", f"**现有岗位**：{s.post_name or '-'}", "",
             f"**组织**：{KIND.get(plan.group.type, '组织')} {plan.group.name}"]
    if plan.adds:
        lines.append("**将追加岗位**：" + "、".join(n for _, n in plan.adds))
    if plan.removes:
        lines.append("**将移除岗位**：" + "、".join(n for _, n in plan.removes))
    if plan.notes:
        lines.append("（" + "；".join(plan.notes) + "）")
    tail = "两项改动一次保存，要么都成功要么都不改。确认后写入 DMS。"
    if dry:
        tail = "**【试运行】点确认只预览，不会写入 DMS。**\n" + tail
    card = {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "修改岗位"}, "template": "orange"},
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(lines) + "\n\n" + tail}},
                {"tag": "action", "actions": [{
                    "tag": "button", "type": "danger", "text": {"tag": "plain_text", "content": "确认修改"},
                    "value": {"act": "fleet_multi", "requester": ctx.requester, "uid": s.user_id_str,
                              "gid": plan.group.group_id, "adds": [p for p, _ in plan.adds],
                              "rms": [p for p, _ in plan.removes], "phone": plan.phone, "dry": dry, "nonce": nonce}}]}]}
    return with_cancel(card, ctx.requester, "fleet_multi", nonce)


confirm_card_multi = _confirm_card_multi
