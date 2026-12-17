"""Feature: create a regular internal employee (内部员工 → 新增) from chat, for an employee number that exists in the HR system.

Command: `创建内部员工 <工号> <手机号> <组织/车队> <岗位> <部门>`, everything in any order, e.g.
         `创建内部员工 GU700043 7725550001 DFW01 站点路区集包 NE Team`
HAR flow (内部员工创建_log.har): getUserNo -> dept-info/treeListV2 -> getUicInfoByJobNumList?jobNum=<工号> (HR: name + mailbox)
-> listGroupPostLessCurrWeight?groupId= -> internalStaffUserAdd {userNo, jobNumber, userName, email, userMold "0", userType "00",
country "US", depts:[id], phoneNumber, baseUserGroupsDTOList:[{groupId, postList:[id]}]}. No password mail is sent (the page
does not call sendUserPwd for these accounts). The name and mailbox come from HR, never from the chat.
No undo (no delete endpoint seen). A job number or phone that already has an account is refused, never created twice.
Two steps like the others: prepare() -> confirm card -> execute() (re-reads everything).
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from ..core.audit import Audit
from ..core.card import with_cancel
from ..core.dms import DmsAuthError, DmsClient, DmsError, Group
from ..core.outcome import CONFIRM, DONE, DRY, ESCALATE, INVALID, NOTFOUND, TOKEN_HELP, Ctx, Outcome
from ..core.security import validate_phone

log = logging.getLogger(__name__)
FEATURE = "create_employee"
JOB_RX = re.compile(r"[A-Za-z]{2}\d{4,9}")
USAGE = ("格式：创建内部员工 <工号> <手机号> <组织/车队> <岗位> <部门>（顺序不限；姓名和邮箱从公司人事系统按工号带出，不用写），"
         "如：创建内部员工 GU700043 7725550001 DFW01 站点路区集包 NE Team")


@dataclass(frozen=True)
class Plan:
    job: str
    name: str
    email: str
    phone: str
    group: Group
    post_id: int
    post_name: str
    dept_id: int
    dept_name: str


class CreateEmployeeService:
    def __init__(self, dms: DmsClient, audit: Audit, fleet, create_staff, *, dry_run: bool):
        self.dms, self.audit, self.fleet, self.staff, self.dry_run = dms, audit, fleet, create_staff, dry_run

    def _base(self, ctx: Ctx, dry: bool, **kw) -> dict:
        return dict(feature=FEATURE, requester=ctx.requester, chat_id=ctx.chat_id, message_id=ctx.message_id,
                    target_kind="internal", dry_run=dry, **kw)

    def _auth(self, e: Exception, base: dict) -> Outcome:
        self.audit.log(event="auth_error", detail=str(e), **base)
        return Outcome(ESCALATE, "DMS 登录已失效，已通知管理员，请稍后再试。", f"DMS token 失效/无权限：{e}\n{TOKEN_HELP}")

    def _taken(self, job: str, phone: str) -> str:
        """Why this employee cannot be created again ("" = free)."""
        for found, what in ((self.dms.search_internal_by_job_number(job), f"工号 {job}"),
                            (self.dms.search_internal_by_phone(phone) or self.dms.search_external_by_phone(phone), f"手机号 {phone}")):
            if found:
                return f"{what} 已经有账号了（员工 {found[0].user_no}），没有创建。"
        return ""

    def prepare(self, job: str, phones: tuple[str, ...], words: tuple[str, ...], ctx: Ctx,
                dry: bool = False) -> tuple[Outcome, Plan | None]:
        dry = dry or self.dry_run
        base = self._base(ctx, dry)
        job = (job or "").strip().upper()
        if not JOB_RX.fullmatch(job):
            return Outcome(INVALID, f"没有识别到工号（如 GU700043）。{USAGE}"), None
        if len(phones) != 1:
            return Outcome(INVALID, f"需要写一个手机号（一次创建一个人）。{USAGE}"), None
        phone, err = validate_phone(phones[0])
        if not phone:
            return Outcome(INVALID, f"手机号有问题：{phones[0]}：{err}"), None
        if not words:
            return Outcome(INVALID, f"缺少组织、岗位和部门。{USAGE}"), None
        try:
            hr = self.dms.uic_info_by_job(job)
            if not hr:
                self.audit.log(event="not_found", detail=f"hr job={job}", **base)
                return Outcome(NOTFOUND, f"公司人事系统里没有工号 {job}，请核对工号。"), None
            name, email = str(hr.get("name") or "").strip(), str(hr.get("email") or "").strip()
            if not name:
                return Outcome(INVALID, f"工号 {job} 在人事系统里没有姓名，没法创建，请联系 HR 补全。"), None
            taken = self._taken(job, phone)
            if taken:
                self.audit.log(event="refused", detail=f"job={job} already exists", **base)
                return Outcome(INVALID, taken), None
            group, rest, bad = self.fleet._group_and_post_text(words)
            if bad:
                self.audit.log(event="not_found", detail=f"words={' '.join(words)[:60]}", **base)
                return bad, None
            dept, post_words, bad = self.staff._split_dept(rest.split())
            if bad:
                self.audit.log(event="not_found", detail="dept", **base)
                return bad, None
            post, bad = self.fleet._find_post(group, " ".join(post_words))
            if bad:
                self.audit.log(event="not_found", detail=f"post={' '.join(post_words)[:40]}", **base)
                return bad, None
        except DmsAuthError as e:
            return self._auth(e, base), None
        except DmsError as e:
            log.exception("DMS error")
            self.audit.log(event="dms_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e)), None
        self.audit.log(event="prepared", detail=f"{job}/{group.name}/{post[1]}/{dept[1]}", **base)
        return Outcome(CONFIRM, f"{job} {name}"), Plan(job, name, email, phone, group, post[0], post[1], dept[0], dept[1])

    def execute(self, job: str, phone: str, group_id: int, post_id: int, dept_id: int, dry: bool, ctx: Ctx) -> Outcome:
        dry = dry or self.dry_run
        base = self._base(ctx, dry)
        job = (job or "").strip().upper()
        if not JOB_RX.fullmatch(job) or not phone:
            return Outcome(INVALID, "请求内容不合法，没有创建，请重新发起。")
        try:
            hr = self.dms.uic_info_by_job(job)
            group = next((g for g in self.dms.list_groups() if g.group_id == group_id), None)
            post = next(((p, n) for p, n, _c in self.dms.group_posts(group_id) if p == post_id), None) if group else None
            dept = next((d for d in self.dms.departments() if d[0] == dept_id), None)
            if not hr or not (group and post and dept):
                return Outcome(NOTFOUND, "工号、组织、岗位或部门已不存在（或组织已停用），没有创建，请重新发起。")
            taken = self._taken(job, phone)
            if taken:
                return Outcome(INVALID, taken)
            name, email = str(hr.get("name") or "").strip(), str(hr.get("email") or "").strip()
            what = f"{job}/{group.name}/{post[1]}/{dept[1]}"
            if dry:
                self.audit.log(event="dry_run", phone=phone, detail=what, **base)
                return Outcome(DRY, f"[试运行] 将创建内部员工 {job} {name}（{group.name} · {post[1]} · {dept[1]}），未写入 DMS。")
            self.audit.log(event="attempt", phone=phone, detail=what, **base)                     # log BEFORE writing
            no = self.dms.next_user_no()
            self.dms.add_internal_employee(no, job, name, email, phone, [{"groupId": group.group_id, "postList": [post[0]]}], [dept[0]])
            self.audit.log(event="ok", phone=phone, target_user_no=no, detail=what, **base)
            return Outcome(DONE, f"已创建内部员工：{job} {name}（员工编号 {no}）\n组织：{group.name}　岗位：{post[1]}　部门：{dept[1]}")
        except DmsAuthError as e:
            return self._auth(e, base)
        except DmsError as e:
            self.audit.log(event="dms_error", phone=phone, detail=str(e), **base)
            return Outcome(ESCALATE, f"创建时 DMS 拒绝：{e.msg or e}\n已转人工处理。", str(e))
        except Exception as e:  # noqa: BLE001 - must reach the owner
            log.exception("unhandled error")
            try:
                self.audit.log(event="error", detail=repr(e), **base)
            except Exception:  # noqa: BLE001
                log.exception("audit also failed")
            return Outcome(ESCALATE, "机器人内部错误，已转人工处理。", repr(e))


def confirm_card(plan: Plan, ctx: Ctx, dry: bool, nonce: str) -> dict:
    kind = {2: "车队", 3: "站点"}.get(plan.group.type, "组织")
    lines = [f"**👤 将创建内部员工**：{plan.job} {plan.name}", f"**手机号**：{plan.phone}",
             f"**邮箱（来自人事系统）**：{plan.email or '无'}",
             f"**组织**：{kind} {plan.group.name}", f"**岗位**：{plan.post_name}", f"**部门**：{plan.dept_name}"]
    tail = "⚠️ 创建后无法撤回。姓名和邮箱取自公司人事系统。确认后写入 DMS。"
    if dry:
        tail = "**【试运行】点确认只预览，不会写入 DMS。**\n" + tail
    card = {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "创建内部员工"}, "template": "orange"},
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(lines) + "\n\n" + tail}},
                {"tag": "action", "actions": [{
                    "tag": "button", "type": "danger", "text": {"tag": "plain_text", "content": "确认创建"},
                    "value": {"act": "create_emp", "requester": ctx.requester, "job": plan.job, "phone": plan.phone,
                              "gid": plan.group.group_id, "pid": plan.post_id, "did": plan.dept_id, "dry": dry, "nonce": nonce}}]}]}
    return with_cancel(card, ctx.requester, "create_emp", nonce)
