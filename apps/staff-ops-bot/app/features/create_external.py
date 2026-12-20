"""Feature: create an EXTERNAL staff member (外部员工管理 → 新增) from a card: name, phone, mailbox, fleet, then the post
(a drop-down of that fleet's posts) and the 多人派送 switch on the confirm card.

HAR flow: getUserNo -> externalStaffUserAdd (userMold "0", userType "01") -> sendUserPwd (the initial password is mailed).
Unlike 创建 (internal temp workers) there is one person per request and the name is typed. A phone that already has an
account (external or internal) is refused, never created twice. No undo: no delete endpoint has been seen.
Two steps like the others: prepare() -> confirm card -> execute() (re-reads everything).
"""
from __future__ import annotations

import logging
import difflib
import re
from dataclasses import dataclass

from ..core.audit import Audit
from ..core.card import cancel_button
from ..core.dms import DmsAuthError, DmsClient, DmsError, Group
from ..core.outcome import CONFIRM, DONE, DRY, ESCALATE, INVALID, NOTFOUND, TOKEN_HELP, Ctx, Outcome
from ..core.security import email_allowed, validate_phone

log = logging.getLogger(__name__)
FEATURE = "create_external"
_EMAIL = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$")
_BAD_NAME = re.compile(r"[<>\x00-\x1f]")
MAX_NAME = 50


@dataclass(frozen=True)
class Plan:
    name: str
    phone: str
    email: str
    group: Group
    posts: tuple[tuple[int, str], ...]      # the posts the operator may assign in that group
    default_post: int


class CreateExternalService:
    def __init__(self, dms: DmsClient, audit: Audit, fleet, *, dry_run: bool, email_domains: list[str],
                 target_email_domains: list[str]):
        self.dms, self.audit, self.fleet, self.dry_run = dms, audit, fleet, dry_run
        self.email_domains, self.target_email_domains = email_domains, target_email_domains

    def _base(self, ctx: Ctx, dry: bool, **kw) -> dict:
        return dict(feature=FEATURE, requester=ctx.requester, chat_id=ctx.chat_id, message_id=ctx.message_id,
                    target_kind="external", dry_run=dry, **kw)

    def _email_ok(self, email: str) -> bool:
        return bool(_EMAIL.match(email))      # external staff: any mailbox domain (the domain list only restricts internal staff)

    def _exists(self, phone: str) -> str:
        found = self.dms.search_external_by_phone(phone) or self.dms.search_internal_by_phone(phone)
        return found[0].user_no if found else ""

    def _auth(self, e: Exception, base: dict) -> Outcome:
        self.audit.log(event="auth_error", detail=str(e), **base)
        return Outcome(ESCALATE, "DMS 登录已失效，已通知管理员，请稍后再试。", f"DMS token 失效/无权限：{e}\n{TOKEN_HELP}")

    # ------------------------------------------------------------------ step 1
    def prepare(self, name: str, phone: str, email: str, fleet_text: str, ctx: Ctx,
                dry: bool = False, post_text: str = "") -> tuple[Outcome, Plan | None]:
        dry = dry or self.dry_run
        base = self._base(ctx, dry)
        name = " ".join(name.split())
        if not name or len(name) > MAX_NAME or _BAD_NAME.search(name):
            return Outcome(INVALID, f"姓名要填 1 到 {MAX_NAME} 个字，且不能含特殊符号。"), None
        p, err = validate_phone(re.sub(r"\D", "", phone))
        if not p:
            return Outcome(INVALID, err or "没有识别到手机号，请把号码发完整。"), None
        email = email.strip()
        if not self._email_ok(email):
            self.audit.log(event="email_invalid", email=email, **base)
            return Outcome(INVALID, "邮箱格式不对，请检查（例：name@example.com）。"), None
        try:
            group, _pos, bad = self.fleet._lookup_group([[fleet_text.strip()]])
            if bad:
                self.audit.log(event="not_found", detail=f"fleet={fleet_text[:40]}", **base)
                return bad, None
            no = self._exists(p)
            if no:
                self.audit.log(event="exists", target_user_no=no, **base)
                return Outcome(INVALID, f"{p} 已经有账号了（员工ID {no}），没有创建。要给他加车队或岗位，请用「添加岗位」。"), None
            posts = tuple((pid, pname) for pid, pname, _c in self.dms.group_posts(group.group_id))
        except DmsAuthError as e:
            return self._auth(e, base), None
        except DmsError as e:
            log.exception("DMS error")
            self.audit.log(event="dms_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e)), None
        if not posts:
            return Outcome(INVALID, f"「{group.name}」在 DMS 里没有可以分配的岗位，没有创建。"), None
        default = next((pid for pid, n in posts if n.strip().casefold() == "driver"), posts[0][0])
        if post_text.strip():
            try:
                hit, bad = self.fleet._find_post(group, post_text.strip())
            except DmsAuthError as e:
                return self._auth(e, base), None
            except DmsError as e:
                log.exception("DMS error")
                return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e)), None
            if bad:
                self.audit.log(event="not_found", detail=f"post={post_text[:40]}", **base)
                near = difflib.get_close_matches(post_text.strip().casefold(), [n.casefold() for _i, n in posts], n=3, cutoff=0.5)
                names = [n for _i, n in posts if n.casefold() in near]
                hint = f" 你是不是想写：{'、'.join(names)}？" if names else ""
                return Outcome(bad.kind, bad.text.split(" 可选：")[0] + hint + " 可选：" + "、".join(n for _i, n in posts[:15])), None
            default = hit[0]
        self.audit.log(event="prepared", detail=f"{group.name} posts={len(posts)}", **base)
        return Outcome(CONFIRM, group.name), Plan(name, p, email, group, posts, default)

    # ------------------------------------------------------------------ step 2
    def execute(self, group_id: int, post_id: int, name: str, phone: str, email: str, multi: bool, dry: bool,
                ctx: Ctx) -> Outcome:
        dry = dry or self.dry_run
        base = self._base(ctx, dry)
        p, _err = validate_phone(re.sub(r"\D", "", phone))
        if not (p and name.strip() and len(name) <= MAX_NAME and self._email_ok(email)):
            return Outcome(INVALID, "请求内容不合法，没有创建账号，请重新发起。")
        no = ""
        try:
            group = next((g for g in self.dms.list_groups() if g.group_id == group_id), None)
            post = next(((pid, n) for pid, n, _c in self.dms.group_posts(group_id) if pid == post_id), None) if group else None
            if not (group and post):
                return Outcome(NOTFOUND, "车队或岗位已不存在（或已停用），没有创建账号，请重新发起。")
            have = self._exists(p)
            if have:
                return Outcome(INVALID, f"{p} 已经有账号了（员工ID {have}），没有创建。")
            what = f"{group.name}/{post[1]}" + ("/多人派送" if multi else "")
            if dry:
                self.audit.log(event="dry_run", phone=p, detail=what, **base)
                return Outcome(DRY, f"[试运行] 将创建外部员工 {name}（{p}），岗位 {what}，初始密码发到 {email}，未写入 DMS。")
            self.audit.log(event="attempt", phone=p, detail=what, **base)                  # log BEFORE writing
            try:
                no = self.dms.next_user_no()
                uid = self.dms.add_external(no, name, p, email, [{"groupId": group.group_id, "postList": [post[0]]}], multi)
            except DmsAuthError:
                raise
            except DmsError as e:
                self.audit.log(event="dms_error", phone=p, detail=str(e), **base)
                return Outcome(ESCALATE, f"创建 {p} 时 DMS 拒绝：{e.msg or e}\n已转人工处理。", f"{e}\nDMS 原文：{e.msg or e}")
            self.audit.log(event="ok", phone=p, target_user_no=no, email=email, detail=what, **base)
            try:
                self.dms.send_user_pwd(uid, email)
            except DmsAuthError:
                raise
            except DmsError as e:
                self.audit.log(event="dms_error", phone=p, target_user_no=no, detail=f"sendUserPwd: {e}", **base)
                return Outcome(ESCALATE, f"账号 {name}（{p}，员工ID {no}）已创建，但发送初始密码失败：{e.msg or e}\n已转人工处理。",
                               f"账号已建（员工ID {no}），sendUserPwd 失败：{e}")
        except DmsAuthError as e:
            out = self._auth(e, base)
            return Outcome(out.kind, out.text + (f"\n账号 {name}（员工ID {no}）可能已经建好了，请到 DMS 核对。" if no else ""), out.owner_note)
        except Exception as e:  # noqa: BLE001 - must reach the owner
            log.exception("unhandled error")
            try:
                self.audit.log(event="error", detail=repr(e), **base)
            except Exception:  # noqa: BLE001
                log.exception("audit also failed")
            return Outcome(ESCALATE, "机器人内部错误，已转人工处理。" + (f"账号（员工ID {no}）可能已建，请到 DMS 核对。" if no else ""), repr(e))
        return Outcome(DONE, f"已创建外部员工 {name}（手机 {p}，员工ID {no}）：{what}。\n初始密码已发到 {email}。")


def confirm_card(plan: Plan, ctx: Ctx, dry: bool, nonce: str, ts: int) -> dict:
    """The post and the 多人派送 switch are chosen on this card (a form, so one click sends them with the confirm)."""
    kind = {2: "车队", 3: "站点"}.get(plan.group.type, "组织")
    lines = [f"**姓名**：{plan.name}", f"**手机号**：{plan.phone}", f"**邮箱**（收初始密码）：{plan.email}",
             f"**{kind}**：{plan.group.name}", "请在下面选好岗位，再点确认。"]
    tail = "⚠️ 创建后无法撤回。确认后写入 DMS，并把初始密码发到上面的邮箱。"
    if dry:
        tail = "**【试运行】点确认只预览，不会写入 DMS。**\n" + tail
    post_opts = [{"text": {"tag": "plain_text", "content": n[:60]}, "value": str(pid)} for pid, n in plan.posts]
    value = {"act": "create_ext", "requester": ctx.requester, "gid": plan.group.group_id, "name": plan.name,
             "phone": plan.phone, "email": plan.email, "dry": dry, "nonce": nonce, "ts": ts}
    form = [{"tag": "select_static", "name": "post", "required": True, "initial_option": str(plan.default_post),
             "placeholder": {"tag": "plain_text", "content": "岗位"}, "options": post_opts},
            {"tag": "select_static", "name": "multi", "required": True, "initial_option": "0",
             "placeholder": {"tag": "plain_text", "content": "多人派送"},
             "options": [{"text": {"tag": "plain_text", "content": "多人派送：不开通"}, "value": "0"},
                         {"text": {"tag": "plain_text", "content": "多人派送：开通"}, "value": "1"}]},
            {"tag": "button", "name": "submit", "action_type": "form_submit", "type": "danger",
             "text": {"tag": "plain_text", "content": "确认创建"}, "value": value}]
    return {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "创建外部员工"}, "template": "orange"},
            "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(lines) + "\n\n" + tail}},
                         {"tag": "form", "name": "f", "elements": form},
                         {"tag": "action", "actions": [cancel_button(ctx.requester, "create_ext", nonce)]}]}
