"""Feature: switch 多人派送 (isMultiDelivery) on / off for an external employee (driver).

HAR: the same externalStaffUserUpdate body as the 修改 dialog, with isMultiDelivery 1 / 0. Two steps like the other
write features: prepare() finds exactly one active person and shows a confirm card, execute() (after 确认) re-reads
the record, writes and verifies. A snapshot is taken first, so 撤回 can put the switch back.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from ..core.audit import Audit
from ..core.parallel import SKIPPED, WRITE_WORKERS, run_all
from ..core.card import with_cancel
from ..core.dms import ACTIVE, per_user, DmsAuthError, DmsClient, DmsError, DmsRateLimited, Staff, same_phone
from ..core.outcome import (CONFIRM, DENIED, DONE, DRY, ESCALATE, INVALID, NOOP, NOTFOUND, TOKEN_HELP, Ctx, Outcome)
from ..core.security import validate_phone

log = logging.getLogger(__name__)
FEATURE = "multi_delivery"
NAME = {"1": "开通", "0": "关闭"}
MAX_BATCH = 20
# an outcome that means "DMS itself is in trouble": the rest of a batch is not attempted
_STOP = ("DMS 登录已失效", "DMS 提示请求过于频繁", "DMS 调用失败", "机器人内部错误")


@dataclass(frozen=True)
class Plan:
    staff: Staff
    phone: str
    to: str                      # "1" on / "0" off
    name: str


@dataclass(frozen=True)
class BatchPlan:
    plans: tuple                 # of Plan: the people that will be changed
    problems: tuple              # of str: "<number>：<why this one is skipped>"
    to: str


def _on(detail: dict) -> str:
    return "1" if str(detail.get("isMultiDelivery") or 0) in ("1", "True", "true") else "0"


class MultiDeliveryService:
    def __init__(self, dms: DmsClient, audit: Audit, global_dry_run: bool):
        self.dms, self.audit, self.global_dry_run = dms, audit, global_dry_run
        self.undo = None

    def _base(self, ctx: Ctx, to: str, dry: bool) -> dict:
        return dict(feature=FEATURE, requester=ctx.requester, chat_id=ctx.chat_id, message_id=ctx.message_id,
                    to_status=to, dry_run=dry)

    @staticmethod
    def _who(staff: Staff, name: str) -> str:
        return f"员工ID {staff.user_no}（{name or staff.name_masked} · {staff.post_name} · {staff.group_names}）"

    def prepare(self, raw_phone: str, to: str, ctx: Ctx, force_dry: bool = False,
                job: str = "") -> tuple[Outcome, Plan | None]:
        """By phone number, or (no phone given) by the driver's employee number `job` (6 digits, exact match)."""
        dry = force_dry or self.global_dry_run
        base = self._base(ctx, to, dry)
        by_job = bool(job) and not raw_phone
        if by_job:
            phone = ""
            base["phone"] = job
        else:
            phone, err = validate_phone(raw_phone)
            if not phone:
                self.audit.log(event="invalid_phone", phone=raw_phone, detail=err, **base)
                return Outcome(INVALID, err), None
            base["phone"] = phone
        user_no = ""
        try:
            if by_job:
                if job.upper().startswith("GL"):                     # GL… is an internal employee's number
                    self.audit.log(event="not_found", detail="internal employee number", **base)
                    return Outcome(NOTFOUND, f"{job} 是内部员工的工号。多人派送只适用于外部员工（司机），请核对工号。"), None
                found = self.dms.search_external_by_user_no(job)
            else:
                found = self.dms.search_external_by_phone(phone)
            if not found:
                self.audit.log(event="not_found", **base)
                what = f"员工ID {job}" if by_job else phone
                return Outcome(NOTFOUND, f"{what} 不存在（外部员工）。多人派送只适用于外部员工（司机），请核对{'工号' if by_job else '手机号'}。"), None
            active = [s for s in found if s.status == ACTIVE]
            if not active:
                self.audit.log(event="not_active", **base)
                return Outcome(INVALID, f"{job if by_job else phone} 对应的员工都已离职，不能修改。"), None
            if len(active) > 1:
                reason = f"匹配到 {len(active)} 个在职员工"
                self.audit.log(event="escalate", detail=reason, **base)
                return Outcome(ESCALATE, f"{reason}，已转人工处理。", reason), None
            staff = active[0]
            user_no = staff.user_no
            detail = self.dms.get_detail(staff.user_id_str)
            name = detail.get("userName") or ""
            if by_job:
                phone = detail.get("phoneNumber") or ""              # the confirm step re-checks the record against this phone
                if not phone:
                    reason = "详情里没有手机号，无法核对"
                    self.audit.log(event="escalate", target_user_no=user_no, detail=reason, **base)
                    return Outcome(ESCALATE, f"{reason}，已转人工处理。", reason), None
            elif not same_phone(detail.get("phoneNumber", ""), phone):
                reason = "详情中的手机号与查询手机号不一致"
                self.audit.log(event="escalate", target_user_no=user_no, detail=reason, **base)
                return Outcome(ESCALATE, f"{reason}，已转人工处理。", reason), None
            if _on(detail) == to:
                self.audit.log(event="noop", target_user_no=user_no, **base)
                return Outcome(NOOP, f"{self._who(staff, name)} 的多人派送已经是「{'已开通' if to == '1' else '未开通'}」，无需修改。"), None
            self.audit.log(event="prepared", target_user_no=user_no, **base)
            return Outcome(CONFIRM, ""), Plan(staff, phone, to, name)
        except Exception as e:  # noqa: BLE001
            return self._fail(e, base, user_no), None

    # ------------------------------------------------------------------ several people at once
    def prepare_batch(self, targets, to: str, ctx: Ctx, force_dry: bool = False) -> tuple[Outcome, BatchPlan | None]:
        """`targets`: (phone, employee number) pairs, one per person. Each one is checked exactly like a single request;
        the people that can be changed go on one confirm card, the others are listed with the reason."""
        if len(targets) > MAX_BATCH:
            return Outcome(INVALID, f"一次最多改 {MAX_BATCH} 个人，你发了 {len(targets)} 个，请分批。"), None
        plans, problems, seen = [], [], set()
        results = run_all(targets, lambda t: self.prepare("" if t[1] else (t[0] or ""), to, ctx, force_dry, job=t[1]))
        for (phone, job), (out, plan) in zip(targets, results):
            label = job if job else (phone or "")
            if out.kind == CONFIRM and plan:
                if plan.staff.user_id_str in seen:
                    problems.append(f"{label}：和前面的是同一个人，只算一次")
                    continue
                seen.add(plan.staff.user_id_str)
                plans.append(plan)
                continue
            problems.append(f"{label}：{out.text}")
        if not plans:
            return Outcome(INVALID, "没有可以修改的人：\n" + "\n".join(f"· {x}" for x in problems)), None
        return Outcome(CONFIRM, ""), BatchPlan(tuple(plans), tuple(problems), to)

    def execute_batch(self, items, to: str, force_dry: bool, ctx: Ctx, progress=None) -> Outcome:
        """`items`: (user_id_str, phone) pairs from the confirm card. Each person goes through `execute` (re-read, phone
        re-check, snapshot, write, verify). A failure of one person does not stop the others; DMS trouble does."""
        items = list(items)[:MAX_BATCH]
        done, same, failed, skipped, notes = [], [], [], [], []
        stop = False
        tick = progress or (lambda *_a: None)
        def one(item):
            uid, phone = item
            return self.execute(str(uid), str(phone), to, force_dry, ctx)

        def progress_now(_n, res):
            fin = [r for r in res if r is not SKIPPED]
            ok = sum(1 for r in fin if r.kind in (DONE, DRY, NOOP))
            tick(ok, len(fin) - ok, len(items), "·")
        results = run_all(items, one, WRITE_WORKERS, stop=lambda o: o.kind in (ESCALATE, DENIED) and o.text.startswith(_STOP),
                          on_done=progress_now)
        for (uid, phone), out in zip(items, results):
            if out is SKIPPED:
                skipped.append(f"{phone or uid}")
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
        head = f"批量{NAME[to]}多人派送：成功 {len(done)} 人" + (f"，无需修改 {len(same)} 人" if same else "") + \
               (f"，失败 {len(failed)} 人" if failed else "") + (f"，未处理 {len(skipped)} 人" if skipped else "") + "。"
        lines = [head] + [f"✅ {x}" for x in done] + [f"➖ {x}" for x in same] + [f"⚠️ {x}" for x in failed] + \
                [f"⏸ {x}：没有处理（前面 DMS 出了问题），请稍后重发" for x in skipped]
        if done:
            lines.append("每个人都可以单独撤回：发「撤回 <手机号>」。")
        text = "\n".join(lines)
        return Outcome(ESCALATE, text, "\n".join(notes) or "批量多人派送有失败") if (failed or skipped) else Outcome(DONE, text)

    @per_user
    def execute(self, user_id_str: str, phone: str, to: str, force_dry: bool, ctx: Ctx) -> Outcome:
        dry = force_dry or self.global_dry_run
        base = self._base(ctx, to, dry)
        base["phone"] = phone
        user_no = ""
        try:
            detail = self.dms.get_detail(user_id_str)
            user_no = str(detail.get("userNo", ""))
            who = f"员工ID {user_no}（{detail.get('userName') or ''}）"
            if not same_phone(detail.get("phoneNumber", ""), phone):
                reason = "详情中的手机号与确认时不一致"
                self.audit.log(event="escalate", target_user_no=user_no, detail=reason, **base)
                return Outcome(ESCALATE, f"{reason}，已转人工处理。", reason)
            if _on(detail) == to:
                self.audit.log(event="noop", target_user_no=user_no, **base)
                return Outcome(NOOP, f"{who} 的多人派送已经是目标状态，无需修改。")
            if dry:
                self.audit.log(event="dry_run", target_user_no=user_no, **base)
                return Outcome(DRY, f"[试运行] {who} 将{NAME[to]}多人派送，未写入 DMS。")
            self.audit.log(event="attempt", target_user_no=user_no, **base)
            sid = self.undo.snapshot(FEATURE, ctx.requester, user_id_str, detail, f"{NAME[to]}多人派送") if self.undo else None
            try:
                self.dms.update_external(detail, str(detail.get("status", "0")), multi=int(to))
            except Exception:
                if sid:
                    self.undo.failed(sid)
                raise
            after = self.dms.get_detail(user_id_str)
            if sid:
                self.undo.applied(sid, after)
            if _on(after) != to:
                reason = f"保存后多人派送仍为 {_on(after)}，与预期 {to} 不符"
                self.audit.log(event="verify_failed", target_user_no=user_no, detail=reason, **base)
                return Outcome(ESCALATE, f"员工ID {user_no} 修改未生效，已转人工处理。", reason)
            self.audit.log(event="ok", target_user_no=user_no, **base)
            return Outcome(DONE, f"{who} 已{NAME[to]}多人派送。")
        except Exception as e:  # noqa: BLE001
            return self._fail(e, base, user_no)

    def _fail(self, e: Exception, base: dict, user_no: str) -> Outcome:
        if isinstance(e, DmsRateLimited):
            self.audit.log(event="dms_rate_limited", target_user_no=user_no, **base)
            return Outcome(DENIED, "DMS 提示请求过于频繁，请稍后再试。")
        if isinstance(e, DmsAuthError):
            self.audit.log(event="auth_error", target_user_no=user_no, detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 登录已失效，已通知管理员，请稍后再试。", f"DMS token 失效/无权限：{e}\n{TOKEN_HELP}")
        if isinstance(e, DmsError):
            log.exception("DMS error")
            self.audit.log(event="dms_error", target_user_no=user_no, detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e))
        log.exception("unhandled error")
        try:
            self.audit.log(event="error", target_user_no=user_no, detail=repr(e), **base)
        except Exception:  # noqa: BLE001
            log.exception("audit also failed")
        return Outcome(ESCALATE, "机器人内部错误，已转人工处理。", repr(e))


def confirm_card(plan: Plan, ctx: Ctx, dry: bool, nonce: str) -> dict:
    s, act = plan.staff, NAME[plan.to]
    body = (f"**员工**：{plan.name or s.name_masked}（员工ID {s.user_no}，外部员工）\n**手机**：{plan.phone}\n"
            f"**站点/组织**：{s.group_names or '-'}\n**岗位**：{s.post_name or '-'}\n\n**多人派送：{'未开通 → 开通' if plan.to == '1' else '已开通 → 关闭'}**")
    tail = "确认后写入 DMS；改错了可以发「撤回」。"
    if dry:
        tail = "**【试运行】点确认只预览，不会写入 DMS。**\n" + tail
    card = {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": f"{act}多人派送"}, "template": "green" if plan.to == "1" else "orange"},
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": f"{body}\n\n{tail}"}},
                {"tag": "action", "actions": [{
                    "tag": "button", "type": "primary", "text": {"tag": "plain_text", "content": f"确认{act}"},
                    "value": {"act": "multi", "requester": ctx.requester, "uid": s.user_id_str, "phone": plan.phone,
                              "to": plan.to, "dry": dry, "nonce": nonce}}]}]}
    return with_cancel(card, ctx.requester, "multi", nonce)


def confirm_card_batch(plan: BatchPlan, ctx: Ctx, dry: bool, nonce: str) -> dict:
    act = NAME[plan.to]
    people = "\n".join(f"· 员工ID {p.staff.user_no}（{p.name or p.staff.name_masked} · {p.staff.post_name or '-'} · {p.staff.group_names or '-'}）"
                       f"：{'未开通 → 开通' if plan.to == '1' else '已开通 → 关闭'}" for p in plan.plans)
    body = f"**{act}多人派送，共 {len(plan.plans)} 人：**\n{people}"
    if plan.problems:
        body += "\n\n**不会处理的（请核对）：**\n" + "\n".join(f"· {x}" for x in plan.problems)
    tail = "确认后逐个写入 DMS；每个人都可以单独发「撤回 <手机号>」改回。"
    if dry:
        tail = "**【试运行】点确认只预览，不会写入 DMS。**\n" + tail
    card = {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": f"批量{act}多人派送"}, "template": "green" if plan.to == "1" else "orange"},
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": f"{body}\n\n{tail}"}},
                {"tag": "action", "actions": [{
                    "tag": "button", "type": "primary", "text": {"tag": "plain_text", "content": f"确认{act} {len(plan.plans)} 人"},
                    "value": {"act": "multi_batch", "requester": ctx.requester, "to": plan.to, "dry": dry, "nonce": nonce,
                              "items": [[p.staff.user_id_str, p.phone] for p in plan.plans]}}]}]}
    return with_cancel(card, ctx.requester, "multi_batch", nonce)
