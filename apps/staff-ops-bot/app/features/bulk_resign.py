"""Feature: set many internal temp workers to 离职 at once, chosen by filters (admin task, status switch STATUS_*).

Command: `批量离职 类型=<临时工|正式员工> 组织=<所属组织名> 姓名开头=<前缀>`  (内部员工, still 在职; the three filters are all written in the command):
  1. the type (临时工 userMold "1" / 正式员工 "0") of the 所属组织 named in the command, still 在职;
  2. whose ONLY 所属组织 is that one (someone who also belongs to another organisation is listed, never touched);
  3. whose real name (from the detail record: the list masks names) starts with the prefix.
Two steps: prepare() lists exactly who would be changed (count + names) on a confirm card; execute() re-runs the same filters,
refuses when the count differs from the card, then writes one person at a time, verifying each and stopping after repeated failures.
Not undoable by 撤回 (no snapshot of internal records); the audit log has every person with `attempt` before and `ok` after.
"""
from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from types import SimpleNamespace as NS

from ..core.audit import Audit
from ..core.parallel import WRITE_WORKERS, run_all
from ..core.card import with_cancel
from ..core.dms import ACTIVE, LEFT, DmsAuthError, DmsClient, DmsError, DmsRateLimited, TempWorker
from ..core.outcome import CONFIRM, DONE, DRY, ESCALATE, INVALID, NOTFOUND, TOKEN_HELP, Ctx, Outcome
from ..features.fleet_add import _norm

log = logging.getLogger(__name__)
FEATURE = "bulk_resign"
MAX_PEOPLE = 300
SHOW = 40
MAX_CONSECUTIVE_FAILS = 3
KINDS = {"临时工": "1", "正式员工": "0"}
USAGE = ("格式：批量离职 类型=<临时工 或 正式员工> 组织=<所属组织名> 姓名开头=<前缀>（只处理内部员工里在职的人，三个条件缺一不可），"
         "如：批量离职 类型=临时工 组织=EWR Sorting Management 姓名开头=EWR")


@dataclass(frozen=True)
class Plan:
    group_id: int                  # the organisation id, or the department id when scope == "dept"
    group_name: str
    prefix: str
    kind: str                      # "临时工" / "正式员工"
    people: tuple                  # ((TempWorker with real name), ...)
    others: tuple = ()             # ("EWR 张三（编号, 其他组织：…）", ...) match the name but belong to another organisation too
    left_already: int = 0
    scope: str = "group"           # "group" = 所属组织, "dept" = 部门 (the same name is looked up as an organisation first, then as a department)


Plan.label = property(lambda self: "所属部门" if self.scope == "dept" else "所属组织")


class BulkResignService:
    def __init__(self, dms: DmsClient, audit: Audit, dry_run: bool):
        self.dms, self.audit, self.dry_run = dms, audit, dry_run

    def _base(self, ctx: Ctx, dry: bool, **kw) -> dict:
        return dict(feature=FEATURE, requester=ctx.requester, chat_id=ctx.chat_id, message_id=ctx.message_id,
                    target_kind="internal", dry_run=dry, **kw)

    def _auth(self, e: Exception, base: dict) -> Outcome:
        self.audit.log(event="auth_error", detail=str(e), **base)
        return Outcome(ESCALATE, "DMS 登录已失效，已通知管理员，请稍后再试。", f"DMS token 失效/无权限：{e}\n{TOKEN_HELP}")

    def _find_scope(self, text: str):
        """`text` as an organisation (所属组织) first; DMS has no such organisation: as a department (部门, deptNames column).
        -> (scope, id, name) | ("many", n, name) when the department name is not unique | None"""
        groups = [g for g in self.dms.list_groups() if _norm(g.name) == _norm(text)]
        if groups:
            return "group", groups[0].group_id, groups[0].name
        depts = [d for d in self.dms.departments() if _norm(d[1]) == _norm(text)]
        if len(depts) == 1:
            return "dept", depts[0][0], depts[0][1]
        return ("many", len(depts), text) if depts else None

    def _select(self, scope: str, scope_id: int, name: str, prefix: str, kind: str) -> Plan:
        """The three filters. Names come from each person's detail record (the list masks them). scope "group": the person's only
        所属组织 is `name`; scope "dept": the person's only 部门 is `name`."""
        workers = (self.dms.search_temp_workers(scope_id, KINDS[kind]) if scope == "group"
                   else self.dms.search_temp_workers(None, KINDS[kind], dept_id=scope_id))
        active = [w for w in workers if w.status == ACTIVE]
        want = _norm(prefix)

        def real(w: TempWorker):
            return self.dms.reveal_worker(w)
        with ThreadPoolExecutor(max_workers=4) as ex:                      # a few at a time: DMS answers 请求频繁 when hammered
            revealed = list(ex.map(real, active))
        people, others = [], []
        for w in revealed:
            if not (w.name or "").strip() or not _norm(w.name).startswith(want):
                continue
            field = w.groups if scope == "group" else w.depts
            if len(field) == 1 and _norm(field[0]) == _norm(name):
                people.append(w)
            else:
                others.append(f"{w.name}（编号 {w.user_no}，所属：{'、'.join(field)}）")
        return Plan(scope_id, name, prefix, kind, tuple(people), tuple(others), len(workers) - len(active), scope)

    def prepare(self, group_text: str, prefix: str, ctx: Ctx, dry: bool = False, kind: str = "") -> tuple[Outcome, Plan | None]:
        dry = dry or self.dry_run
        base = self._base(ctx, dry)
        group_text, prefix = " ".join((group_text or "").split()), " ".join((prefix or "").split())
        if kind not in KINDS:
            return Outcome(INVALID, f"没有写员工类型（临时工 / 正式员工），为防止范围写错，必须写明。{USAGE}"), None
        if not group_text or not prefix:
            return Outcome(INVALID, USAGE), None
        if len(_norm(prefix)) < 2:
            return Outcome(INVALID, f"姓名开头太短，范围会太大，请至少写 2 个字符。{USAGE}"), None
        try:
            found = self._find_scope(group_text)
            if found and found[0] == "many":
                return Outcome(INVALID, f"部门「{group_text}」在 DMS 里有 {found[1]} 个同名的，机器人不替你选，请到 DMS 处理。"), None
            if not found:
                near = [g.name for g in self.dms.list_groups() if _norm(group_text) in _norm(g.name)][:6] + \
                       [d[1] for d in self.dms.departments() if _norm(group_text) in _norm(d[1])][:6]
                self.audit.log(event="not_found", detail=f"group={group_text[:60]}", **base)
                return Outcome(NOTFOUND, f"找不到所属组织或部门「{group_text}」。" + (f"相近的有：{'、'.join(dict.fromkeys(near))}。" if near else "请核对名称。")), None
            plan = self._select(found[0], found[1], found[2], prefix, kind)
        except DmsAuthError as e:
            return self._auth(e, base), None
        except DmsError as e:
            log.exception("DMS error")
            self.audit.log(event="dms_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e)), None
        if not plan.people:
            extra = ("\n名字符合但还属于其他组织、没有处理的：\n" + "\n".join(f"· {x}" for x in plan.others[:SHOW])) if plan.others else ""
            return Outcome(NOTFOUND, f"没有符合条件的人（内部员工 · {plan.kind} · 在职 · {plan.label}只有「{plan.group_name}」· 姓名以「{prefix}」开头）。{extra}"), None
        if len(plan.people) > MAX_PEOPLE:
            return Outcome(INVALID, f"符合条件的有 {len(plan.people)} 人，超过一次最多 {MAX_PEOPLE} 人，条件可能写宽了，请收窄后再试。"), None
        self.audit.log(event="prepared", detail=f"{plan.group_name}/{prefix} n={len(plan.people)} others={len(plan.others)}", **base)
        return Outcome(CONFIRM, f"{plan.group_name} · {prefix}* · {len(plan.people)} 人"), plan

    def execute(self, group_id: int, prefix: str, expect: int, dry: bool, ctx: Ctx, kind: str = "临时工", scope: str = "group",
                progress=None) -> Outcome:
        dry = dry or self.dry_run
        base = self._base(ctx, dry)
        done, failed, abort = [], [], ""
        try:
            if scope == "dept":
                dept = next((d for d in self.dms.departments() if d[0] == group_id), None)
                group = NS(group_id=dept[0], name=dept[1]) if dept else None
            else:
                group = next((g for g in self.dms.list_groups() if g.group_id == group_id), None)
            if not group:
                return Outcome(NOTFOUND, "所属组织或部门已不存在，没有修改任何人，请重新发起。")
            if kind not in KINDS:
                return Outcome(INVALID, "员工类型不对，没有修改任何人，请重新发起。")
            plan = self._select(scope, group.group_id, group.name, prefix, kind)
            if len(plan.people) != expect:
                self.audit.log(event="list_changed", detail=f"card {expect}, now {len(plan.people)}", **base)
                return Outcome(INVALID, f"名单在你发起之后变了（卡片上是 {expect} 人，现在是 {len(plan.people)} 人），为安全起见没有修改任何人，请重新发起。")
            what = f"{group.name}/{kind}/{prefix}"
            if dry:
                self.audit.log(event="dry_run", detail=f"{what} n={len(plan.people)}", **base)
                return Outcome(DRY, f"[试运行] 将把 {len(plan.people)} 人设为离职（{what}），未写入 DMS。")
            tick = progress or (lambda done_n, failed_n, total, name: None)
            total = len(plan.people)
            tick(0, 0, total, "")
            lock = threading.Lock()
            streak = [0]

            def one(w):
                """One person; a few run at a time. A DMS refusal is recorded; an auth failure is raised to the caller."""
                wb = dict(base, target_user_no=w.user_no)
                try:
                    detail = self.dms.get_detail(w.user_id_str)                      # re-read: write exactly what is there now
                    if str(detail.get("status", "")) != ACTIVE or str(detail.get("userMold", "")) != KINDS[kind]:
                        return "same"                                                 # changed meanwhile: leave it
                    self.audit.log(event="attempt", detail=what, **wb)               # log BEFORE writing
                    self.dms.update_internal_status(detail, LEFT)
                    after = self.dms.get_detail(w.user_id_str)
                    if str(after.get("status", "")) != LEFT:
                        raise DmsError(None, "saved but the status is not 离职 afterwards")
                    self.audit.log(event="ok", detail=what, **wb)
                    with lock:
                        done.append(w)
                        streak[0] = 0
                    return "done"
                except DmsAuthError:
                    raise
                except (DmsError, DmsRateLimited) as e:
                    self.audit.log(event="dms_error", detail=str(e), **wb)
                    with lock:
                        failed.append((w, str(e)[:80]))
                        streak[0] += 1
                    return ("failed", str(e))

            def stops(res) -> bool:
                with lock:
                    return streak[0] >= MAX_CONSECUTIVE_FAILS

            run_all(plan.people, one, WRITE_WORKERS, stop=stops,
                    on_done=lambda _n, _res: tick(len(done), len(failed), total, ""))
            if streak[0] >= MAX_CONSECUTIVE_FAILS:
                abort = f"连续 {streak[0]} 人失败，已中止：{failed[-1][1]}"
        except DmsAuthError as e:
            out = self._auth(e, base)
            return Outcome(out.kind, out.text + (f"\n已设为离职 {len(done)} 人。" if done else ""), out.owner_note)
        except Exception as e:  # noqa: BLE001 - must reach the owner
            log.exception("unhandled error")
            return Outcome(ESCALATE, "机器人内部错误，已转人工处理。" + (f"已设为离职 {len(done)} 人。" if done else ""), repr(e))
        tick(len(done), len(failed), len(plan.people), "")
        left = len(plan.people) - len(done) - len(failed)
        lines = [f"批量离职（{what}）：已设为离职 {len(done)} 人" + (f"，失败 {len(failed)} 人" if failed else "") + "。"]
        if failed:
            lines.append("失败：" + "；".join(f"{w.name}（{r}）" for w, r in failed[:10]))
        if abort:
            lines.append(f"{abort}\n还有 {left} 人没有处理，请人工检查后重发（已处理的会被跳过）。")
        if done:
            lines.append("已处理：" + "、".join(w.name for w in done[:SHOW]) + (f"…等共 {len(done)} 人" if len(done) > SHOW else ""))
        bad = bool(failed or abort)
        return Outcome(ESCALATE if bad else DONE, "\n".join(lines), "\n".join(lines) if bad else "")


def confirm_card(plan: Plan, ctx: Ctx, dry: bool, nonce: str) -> dict:
    n = len(plan.people)
    names = "\n".join(f"· {w.name}（编号 {w.user_no}）" for w in plan.people[:SHOW]) + (f"\n…等共 {n} 人，只显示前 {SHOW} 个" if n > SHOW else "")
    lines = [f"**将把 {n} 人设为【离职】**", f"筛选条件：内部员工 · {plan.kind} · 当前在职 · "
             f"{plan.label}只有「{plan.group_name}」· 姓名以「{plan.prefix}」开头", "", names]
    if plan.others:
        lines.append(f"\n**名字符合、但还属于其他组织，不处理（{len(plan.others)} 人）：**\n" + "\n".join(f"· {x}" for x in plan.others[:10]))
    tail = "⚠️ 设为离职后，这些人会无法使用；机器人不能一键撤回。确认后逐个写入 DMS。"
    if dry:
        tail = "**【试运行】点确认只预览，不会写入 DMS。**\n" + tail
    card = {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "批量设为离职"}, "template": "red"},
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(lines) + "\n\n" + tail}},
                {"tag": "action", "actions": [{
                    "tag": "button", "type": "danger", "text": {"tag": "plain_text", "content": f"确认设为离职（{n} 人）"},
                    "value": {"act": "bulk_resign", "requester": ctx.requester, "gid": plan.group_id, "prefix": plan.prefix, "kind": plan.kind, "scope": plan.scope,
                              "n": n, "dry": dry, "nonce": nonce}}]}]}
    return with_cancel(card, ctx.requester, "bulk_resign", nonce)

