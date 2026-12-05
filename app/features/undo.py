"""Feature: 撤回 — put an external employee back to the state stored before the bot's last change.

`撤回 <手机号>` (or just `撤回` = my own last change) -> confirm card showing what comes back -> restore.
Repeating it goes one step further back (snapshots of the last steps are kept per person).
Covers what the bot changes on an employee record: 添加/移除岗位 (also compound) and 在职/离职.
NOT undoable: 重置密码 (a new password was already mailed), 加菜单权限 (needs DMS's remove-menu call, not captured yet)."""
from __future__ import annotations

import logging
import time

from ..core.audit import Audit
from ..core.card import with_cancel
from ..core.dms import per_user, STATUS_NAME, DmsAuthError, DmsClient, DmsError, same_phone
from ..core.outcome import CONFIRM, DENIED, DONE, DRY, ESCALATE, INVALID, NOOP, NOTFOUND, Ctx, Outcome
from ..core.security import validate_phone
from ..core.undo import Entry, UndoStore, same_state, state_of

log = logging.getLogger(__name__)
FEATURE = "undo"
KIND = {2: "车队", 3: "站点"}
NOTHING = ("没有可撤回的记录。只有机器人改过的「添加/移除岗位」「在职/离职」能撤回；"
           "重置密码没法撤回；刚做完的「加菜单权限」直接发「撤回」可以撤销，更早的请用「减权限」。")


class UndoService:
    def __init__(self, dms: DmsClient, audit: Audit, store: UndoStore, dry_run: bool = False,
                 dry_features: dict[str, bool] | None = None):
        """dry_run: the fleet switch (FLEET_DRY_RUN), the default for every step. dry_features: a different switch for
        steps made by another feature (e.g. {"status": STATUS_DRY_RUN}). A dry-run feature never writes, undo included."""
        self.dms, self.audit, self.store, self.dry_run = dms, audit, store, dry_run
        self.dry_features = dry_features or {}
        self.tasks = None                     # TaskBackup, set by the bot: his 派送任务 are copied before undo removes a 车队/岗位

    def _dry(self, feature: str) -> bool:
        return self.dry_features.get(feature, self.dry_run)

    def _backup_tasks(self, ctx: Ctx, detail: dict, new_dtos, base: dict) -> Outcome | None:
        """Undoing an "add" takes a 车队/岗位 away: copy his tasks and waybills first. None = done or nothing to protect;
        an Outcome = the copy failed and the caller must return it WITHOUT writing."""
        if not self.tasks:
            return None
        have = {(int(g["groupId"]), int(p)) for g in detail.get("baseUserGroupsInfoVOS") or [] for p in g.get("postList") or []}
        keep = {(int(d["groupId"]), int(p)) for d in new_dtos for p in d.get("postList") or []}
        if not (have - keep):
            return None
        try:
            n_tasks, n_way = self.tasks.save(FEATURE, ctx.requester, detail, "撤回")
        except Exception as e:  # noqa: BLE001 - no backup means no change
            self.audit.log(event="task_backup_failed", target_user_no=str(detail.get("userNo", "")), detail=repr(e)[:200], **base)
            return Outcome(ESCALATE, f"工号 {detail.get('userNo', '')} 名下的任务没能先备份，所以没有撤回。请稍后重试，仍不行请找 IT。",
                           f"task backup failed: {e!r}"[:300])
        self.audit.log(event="task_backup", target_user_no=str(detail.get("userNo", "")),
                       detail=f"tasks={n_tasks} waybills={n_way}", **base)
        return None

    def _base(self, ctx: Ctx, **kw) -> dict:
        return dict(feature=FEATURE, requester=ctx.requester, chat_id=ctx.chat_id, message_id=ctx.message_id,
                    target_kind="external", dry_run=self.dry_run, **kw)

    # ------------------------------------------------------------------ rendering
    def _render(self, state: dict) -> str:
        groups = {g.group_id: g for g in self.dms.list_groups()}
        lines = [f"在职状态：{STATUS_NAME.get(state.get('status', ''), state.get('status', ''))}"]
        for d in state.get("dtos") or []:
            g = groups.get(int(d["groupId"]))
            try:
                names = {p: n for p, n, _c in self.dms.group_posts(int(d["groupId"]))}
            except DmsError:
                names = {}
            posts = "、".join(names.get(p, f"岗位#{p}") for p in d["postList"]) or "无岗位"
            lines.append(f"· {KIND.get(g.type, '组织') if g else '组织'} {g.name if g else d['groupId']}：{posts}")
        if not state.get("dtos"):
            lines.append("· （没有组织）")
        if state.get("multi"):
            lines.append("多人派送：已开通")
        return "\n".join(lines)

    # ------------------------------------------------------------------ step 1
    def prepare(self, raw_phone: str | None, ctx: Ctx, privileged: bool = True,
                uid: str | None = None, eid: int | None = None) -> tuple[Outcome, dict | None]:
        """(CONFIRM, card) or (final outcome, None). `privileged` (owner / IT group) may undo other people's steps;
        everybody else only their own. `uid`/`eid` (the 撤回 button of a success card) name the employee and the step
        directly; the step must still be that employee's newest one."""
        base = self._base(ctx)
        try:
            if uid:
                phone = ""
                if not self.store.steps(uid, 1) or (eid is not None and self.store.steps(uid, 1)[0].id != eid):
                    return Outcome(NOOP, "这一步已经撤回，或这位员工之后又有新的操作；请重新发「撤回」。"), None
            elif raw_phone:
                phone, err = validate_phone(raw_phone)
                if not phone:
                    return Outcome(INVALID, err), None
                found = self.dms.search_external_by_phone(phone)
                if len(found) != 1:
                    self.audit.log(event="not_found", phone=phone, **base)
                    return Outcome(NOTFOUND, f"{phone} 没有找到唯一的外部员工。"), None
                uid = found[0].user_id_str
            else:
                last = self.store.latest_by(ctx.requester)
                if not last:
                    return Outcome(NOOP, NOTHING), None
                if last.state == "noundo":                # my newest change is one the bot cannot take back: say so, never
                    self.audit.log(event="not_undoable", detail=f"latest is {last.feature}: {last.label}"[:200], **base)   # undo an OLDER one
                    return Outcome(NOOP, f"你最近一次操作是「{last.label}」（{last.when}），这类操作机器人还不能撤回，"
                                         "所以没有动你更早的任何修改。\n"
                                         + ("菜单权限请到 DMS「菜单分配」里手动取消，或找 IT。" if last.feature == "menu_grant" else
                                            "请找 IT 处理。")
                                         + "\n要撤回某个人更早的「添加/移除岗位」「在职/离职」，请发：撤回 <手机号>。"), None
                uid, phone = last.user_id_str, ""
            steps = self.store.steps(uid, 2)
            if not steps:
                return Outcome(NOOP, NOTHING), None
            detail = self.dms.get_detail(uid)
            if phone and not same_phone(detail.get("phoneNumber", ""), phone):
                return Outcome(ESCALATE, "详情中的手机号与查询手机号不一致，已转人工处理。", "undo: phone mismatch"), None
            head = steps[0]
            if not privileged and head.requester != ctx.requester:
                self.audit.log(event="denied", detail=f"step {head.id} was made by someone else", **base)
                return Outcome(DENIED, "最近这一步是别人做的，只有 IT 组或管理员能撤回别人的操作。"), None
            now_state = state_of(detail)
            drift = not same_state(now_state, head.after)
            name, real_phone, no = detail.get("userName") or "", detail.get("phoneNumber") or phone, detail.get("userNo", "")
            body = (f"**员工**：{name}（工号 {no}，外部员工）\n**手机**：{real_phone}\n\n"
                    f"**要撤回的操作**（{head.when}）：{head.label}\n\n"
                    f"**撤回后恢复为：**\n{self._render(head.before)}\n\n**现在是：**\n{self._render(now_state)}")
            if len(steps) > 1:
                body += f"\n\n再往前一步（{steps[1].when}）：{steps[1].label}。撤回完这一步后，再发一次「撤回」可继续往前。"
            if drift:
                body += ("\n\n⚠️ **这次操作之后，这位员工又被改过**（可能是别人在 DMS 里改的）。"
                         "撤回会把他恢复成上面「撤回后」的样子，覆盖这些后来的修改，请核对。")
            self.audit.log(event="prepared", target_user_no=str(no), detail=f"step {head.id}: {head.label}"[:200], **base)
            nonce = f"{ctx.message_id}-{int(time.time() * 1000)}"
            card = {"config": {"wide_screen_mode": True},
                    "header": {"title": {"tag": "plain_text", "content": "撤回上一步操作"}, "template": "red"},
                    "elements": [
                        {"tag": "div", "text": {"tag": "lark_md", "content": body + "\n\n确认后写入 DMS。"}},
                        {"tag": "action", "actions": [{
                            "tag": "button", "type": "danger", "text": {"tag": "plain_text", "content": "确认撤回"},
                            "value": {"act": "undo", "requester": ctx.requester, "uid": uid, "eid": head.id,
                                      "phone": phone, "nonce": nonce}}]}]}
            return Outcome(CONFIRM, ""), with_cancel(card, ctx.requester, "undo", nonce)
        except DmsAuthError as e:
            return Outcome(ESCALATE, "DMS 登录已失效，已转人工处理。", str(e)), None
        except Exception as e:  # noqa: BLE001
            log.exception("undo prepare failed")
            return Outcome(ESCALATE, "撤回准备失败，已转人工处理。", repr(e)), None

    # ------------------------------------------------------------------ step 2
    @per_user
    def execute(self, uid: str, entry_id: int, ctx: Ctx) -> Outcome:
        base = self._base(ctx)
        user_no = ""
        try:
            entry = self.store.get(entry_id)
            if not entry or entry.user_id_str != uid:
                return Outcome(NOTFOUND, "找不到这条操作记录，请重新发起。")
            if entry.state == "undone":
                return Outcome(NOOP, "这一步已经撤回过了。")
            steps = self.store.steps(uid, 1)
            if entry.state != "applied" or not steps or steps[0].id != entry.id:
                return Outcome(INVALID, "这位员工之后又有新的操作，请重新发「撤回」。")
            detail = self.dms.get_detail(uid)
            user_no = str(detail.get("userNo", ""))
            if self._dry(entry.feature):
                self.audit.log(event="dry_run", target_user_no=user_no, detail=f"undo step {entry.id}: {entry.label}"[:200], **base)
                return Outcome(DRY, f"[试运行] 工号 {user_no} 将撤回：{entry.label}，未写入 DMS。")
            bad = self._backup_tasks(ctx, detail, list(entry.before["dtos"]), base)
            if bad:
                return bad
            # the record as it is NOW is copied (raw) before it is overwritten; a copy that cannot be stored stops the write.
            # The row is marked undone at once so it never shows up as a step of its own (an undo is not chained).
            sid = self.store.snapshot(FEATURE, ctx.requester, uid, detail, f"撤回前：{entry.label}"[:300])
            self.store.undone(sid)
            self.audit.log(event="attempt", target_user_no=user_no, detail=f"undo step {entry.id}: {entry.label}"[:200], **base)
            self.dms.update_external_state(detail, entry.before["status"], list(entry.before["dtos"]), entry.before.get("multi"))
            after = self.dms.get_detail(uid)
            if not same_state(state_of(after), entry.before):
                reason = "撤回后员工详情与撤回前的快照不符"
                self.audit.log(event="verify_failed", target_user_no=user_no, detail=reason, **base)
                return Outcome(ESCALATE, f"工号 {user_no} 撤回未完全生效，已转人工处理。", reason)
            self.store.undone(entry.id)
            self.audit.log(event="ok", target_user_no=user_no, detail=f"undone step {entry.id}", **base)
            more = len(self.store.steps(uid, 1))
            return Outcome(DONE, f"工号 {user_no}（{detail.get('userName') or ''}）已撤回：{entry.label}。\n\n"
                                 f"该员工目前：\n{self._render(state_of(after))}"
                                 + ("\n\n还可以再发一次「撤回」往前一步。" if more else ""))
        except DmsAuthError as e:
            self.audit.log(event="auth_error", target_user_no=user_no, detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 登录已失效，已转人工处理。", str(e))
        except DmsError as e:
            self.audit.log(event="dms_error", target_user_no=user_no, detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e))
        except Exception as e:  # noqa: BLE001
            log.exception("undo failed")
            self.audit.log(event="error", target_user_no=user_no, detail=repr(e), **base)
            return Outcome(ESCALATE, "机器人内部错误，已转人工处理。", repr(e))
