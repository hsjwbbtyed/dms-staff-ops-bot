"""Feature: create internal temp workers (内部员工 → 新增临时工) for an organisation + post, from chat.

Command: `创建 <组织/车队> <岗位> <部门> <手机号…> <邮箱>`, everything in any order, e.g.
         `创建 TAL-AMG Station Sorter NE Team 7725550001 7725550002 someone@gmail.com`
  * one phone number = one account (at most MAX_ACCOUNTS); the account's name is its phone number (as the 新增 page)
  * organisation = a 所属组织 name, post = a post the operator may assign there, 部门 = a name from the 部门 tree
    (it may contain spaces: "NE Team" is found as a run of consecutive words, so the order never matters)
  * the mailbox receives each account's initial password (sendUserPwd); the DMS user number comes from getUserNo.
HAR flow: getUserNo -> internalStaffInformalUserAdd -> sendUserPwd. DMS refuses a disabled organisation ("所属组织已禁用").
There is no undo (no delete endpoint seen). A phone that already has an account is skipped, never created twice.
A DMS refusal stops the batch and is passed to the owner (ESCALATE) with DMS's own message.
Two steps like the others: prepare() -> confirm card -> execute() (re-reads everything).
"""
from __future__ import annotations

import logging
import re

from ..core.audit import Audit
from ..core.textkey import norm_key
from ..core.card import with_cancel
from ..core.dms import DmsAuthError, DmsClient, DmsError, Group
from ..core.outcome import CONFIRM, DONE, DRY, ESCALATE, INVALID, NOTFOUND, TOKEN_HELP, Ctx, Outcome
from ..core.security import email_allowed, validate_phone
from dataclasses import dataclass

log = logging.getLogger(__name__)
FEATURE = "create_staff"
MAX_ACCOUNTS = 5
USAGE = ("格式：创建 <组织/车队> <岗位> <部门> <手机号…> <邮箱>（顺序不限；一个手机号一个账号，最多 "
         f"{MAX_ACCOUNTS} 个；邮箱用来收初始密码），如：创建 TAL-AMG Station Sorter NE Team 7725550001 name@gmail.com")


def _norm(s: str) -> str:
    return norm_key(s)


@dataclass(frozen=True)
class Plan:
    group: Group
    post_id: int
    post_name: str
    dept_id: int
    dept_name: str
    phones: tuple[str, ...]          # the ones that will be created
    email: str
    exists: tuple[str, ...] = ()     # "<phone>：已有账号（工号 …）", skipped
    name: str = ""                   # 姓名 (the form); empty = the account is named by its phone, as the chat command always did
    country: str = "US"              # 国家编码
    more_posts: tuple[tuple[int, str], ...] = ()     # further posts in the SAME organisation (the form allows several)


class CreateService:
    def __init__(self, dms: DmsClient, audit: Audit, fleet, *, dry_run: bool, email_domains: list[str],
                 target_email_domains: list[str]):
        self.dms, self.audit, self.fleet, self.dry_run = dms, audit, fleet, dry_run     # fleet: FleetService (lookups)
        self.email_domains, self.target_email_domains = email_domains, target_email_domains

    def _base(self, ctx: Ctx, dry: bool, **kw) -> dict:
        return dict(feature=FEATURE, requester=ctx.requester, chat_id=ctx.chat_id, message_id=ctx.message_id,
                    target_kind="internal", dry_run=dry, **kw)

    def _email_ok(self, email: str) -> bool:
        allowed = list(self.email_domains) + [d for d in self.target_email_domains if d not in self.email_domains]
        return email_allowed(allowed if self.email_domains else [], email)

    # ------------------------------------------------------------------ resolving
    def _split_dept(self, words: list[str]) -> tuple[tuple[int, str] | None, list[str], Outcome | None]:
        """The longest run of consecutive words that spells a department -> (dept, the other words)."""
        depts = self.dms.departments()
        by_name: dict[str, list[tuple[int, str]]] = {}
        for d in depts:
            by_name.setdefault(_norm(d[1]), []).append(d)
        for size in range(len(words), 0, -1):
            for i in range(len(words) - size + 1):
                hit = by_name.get(_norm(" ".join(words[i:i + size])))
                if hit:
                    if len(hit) > 1:
                        return None, [], Outcome(INVALID, f"部门「{hit[0][1]}」在 DMS 里有 {len(hit)} 个同名的，机器人不替你选，请到 DMS 处理。")
                    return hit[0], words[:i] + words[i + size:], None
        sample = "、".join(n for _, n in depts[:8])
        return None, [], Outcome(INVALID, f"指令里没有找到部门（部门必填，写 DMS 里的部门名，如 NE Team）。{('部门例如：' + sample) if sample else ''}")

    def _exists(self, phone: str) -> str:
        found = self.dms.search_internal_by_phone(phone) or self.dms.search_external_by_phone(phone)
        return f"{phone}：已有账号（工号 {found[0].user_no}）" if found else ""

    # ------------------------------------------------------------------ step 1
    def prepare(self, phones: tuple[str, ...], words: tuple[str, ...], email: str, ctx: Ctx,
                dry: bool = False) -> tuple[Outcome, Plan | None]:
        dry = dry or self.dry_run
        base = self._base(ctx, dry)
        if not phones or not words or not email:
            miss = "手机号" if not phones else "邮箱（收初始密码）" if not email else "组织、岗位和部门"
            return Outcome(INVALID, f"缺少{miss}。{USAGE}"), None
        if len(phones) > MAX_ACCOUNTS:
            return Outcome(INVALID, f"一次最多创建 {MAX_ACCOUNTS} 个账号，你给了 {len(phones)} 个，请分批发。"), None
        if not self._email_ok(email):
            self.audit.log(event="email_domain_denied", email=email, **base)
            return Outcome(INVALID, "邮箱域名不在允许范围内（允许：" + "、".join(
                list(self.email_domains) + list(self.target_email_domains)) + "）。"), None
        good, bad_phones = [], []
        for raw in phones:
            p, err = validate_phone(raw)
            (good.append(p) if p else bad_phones.append(f"{raw}：{err}"))
        if bad_phones:
            return Outcome(INVALID, "手机号有问题：\n" + "\n".join(f"· {x}" for x in bad_phones)), None
        good = list(dict.fromkeys(good))
        try:
            group, rest, bad = self.fleet._group_and_post_text(words)
            if bad:
                self.audit.log(event="not_found", detail=f"words={' '.join(words)[:60]}", **base)
                return bad, None
            dept, post_words, bad = self._split_dept(rest.split())
            if bad:
                self.audit.log(event="not_found", detail="dept", **base)
                return bad, None
            post, bad = self.fleet._find_post(group, " ".join(post_words))
            if bad:
                self.audit.log(event="not_found", detail=f"post={' '.join(post_words)[:40]}", **base)
                return bad, None
            skipped = [x for x in (self._exists(p) for p in good) if x]
            todo = tuple(p for p in good if not any(s.startswith(p + "：") for s in skipped))
        except DmsAuthError as e:
            return self._auth(e, base), None
        except DmsError as e:
            log.exception("DMS error")
            self.audit.log(event="dms_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e)), None
        if not todo:
            return Outcome(INVALID, "这些手机号都已经有账号了，没有创建：\n" + "\n".join(f"· {x}" for x in skipped)), None
        self.audit.log(event="prepared", detail=f"{group.name}/{post[1]}/{dept[1]} n={len(todo)} skipped={len(skipped)}", **base)
        return Outcome(CONFIRM, f"{group.name} · {post[1]}"), Plan(group, post[0], post[1], dept[0], dept[1], todo, email,
                                                                     tuple(skipped))

    COUNTRIES = (("美国 US", "US"), ("加拿大 CA", "CA"), ("中国 CN", "CN"), ("墨西哥 MX", "MX"))

    def _resolve_posts(self, group: Group, text: str) -> tuple[list[tuple[int, str]], Outcome | None]:
        """One post, or several separated by , ， 、 ; / : the whole text first (so "签到，签退" finds the ONE post that has both
        words), then each piece on its own."""
        one, bad = self.fleet._find_post(group, text)
        if one:
            return [one], None
        parts = [x.strip() for x in re.split(r"[,，、;；/]+", text) if x.strip()]
        if len(parts) < 2:
            return [], bad
        found: list[tuple[int, str]] = []
        for part in parts:
            hit, bad2 = self.fleet._find_post(group, part)
            if bad2:
                return [], bad2
            if hit not in found:
                found.append(hit)
        return found, None

    def prepare_form(self, name: str, phone: str, email: str, country: str, dept_text: str, org_text: str, posts_text: str,
                     ctx: Ctx, dry: bool = False) -> tuple[Outcome, Plan | None]:
        """The 新增临时工 card (DMS page fields): 姓名, 手机, 邮箱 (optional), 国家编码, 部门, 组织 + 岗位 (several allowed)."""
        dry = dry or self.dry_run
        base = self._base(ctx, dry)
        name = " ".join(name.split())
        if not name or len(name) > 60 or re.search(r"[<>{}\\\[\]|;`$]", name):
            return Outcome(INVALID, "姓名要填 1 到 60 个字，且不能含特殊符号。"), None
        p, err = validate_phone(re.sub(r"\D", "", phone))
        if not p:
            return Outcome(INVALID, err or "没有识别到手机号。"), None
        email = email.strip()
        if email and not self._email_ok(email):
            self.audit.log(event="email_domain_denied", email=email, **base)
            return Outcome(INVALID, "邮箱域名不在允许范围内或格式不对（允许：" + "、".join(
                list(self.email_domains) + list(self.target_email_domains)) + "）。邮箱可以不填。"), None
        if country not in {v for _t, v in self.COUNTRIES}:
            country = "US"
        try:
            group, _pos, bad = self.fleet._lookup_group([[org_text.strip()]])
            if bad:
                self.audit.log(event="not_found", detail=f"org={org_text[:40]}", **base)
                return bad, None
            dept, rest, bad = self._split_dept(dept_text.split())
            if bad or rest:
                self.audit.log(event="not_found", detail="dept", **base)
                return bad or Outcome(NOTFOUND, f"部门「{dept_text}」在 DMS 里找不到，请重新选。"), None
            posts, bad = self._resolve_posts(group, posts_text.strip())
            if bad:
                self.audit.log(event="not_found", detail=f"post={posts_text[:40]}", **base)
                return bad, None
            found = self._exists(p)
        except DmsAuthError as e:
            return self._auth(e, base), None
        except DmsError as e:
            log.exception("DMS error")
            self.audit.log(event="dms_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e)), None
        if found:
            return Outcome(INVALID, f"{found}，没有创建。要给他加组织或岗位，请用「添加岗位」。"), None
        self.audit.log(event="prepared", detail=f"{group.name}/{'+'.join(n for _i, n in posts)}/{dept[1]} form", **base)
        return Outcome(CONFIRM, f"{group.name} · {posts[0][1]}"), Plan(group, posts[0][0], posts[0][1], dept[0], dept[1], (p,),
                                                                       email, (), name, country, tuple(posts[1:]))

    def _auth(self, e: Exception, base: dict) -> Outcome:
        self.audit.log(event="auth_error", detail=str(e), **base)
        return Outcome(ESCALATE, "DMS 登录已失效，已通知管理员，请稍后再试。", f"DMS token 失效/无权限：{e}\n{TOKEN_HELP}")

    # ------------------------------------------------------------------ step 2
    def execute(self, group_id: int, post_id: int, dept_id: int, phones: list[str], email: str, dry: bool,
                ctx: Ctx, name: str = "", country: str = "US", more_post_ids: tuple[int, ...] = ()) -> Outcome:
        dry = dry or self.dry_run
        base = self._base(ctx, dry)
        form = bool(name)                                   # the form: one person, mailbox optional
        if not phones or len(phones) > (1 if form else MAX_ACCOUNTS) or (not (form and not email) and not self._email_ok(email)):
            return Outcome(INVALID, "请求内容不合法，没有创建任何账号，请重新发起。")
        done: list[str] = []
        try:
            group = next((g for g in self.dms.list_groups() if g.group_id == group_id), None)
            avail = {p: n for p, n, _c in self.dms.group_posts(group_id)} if group else {}
            post = (post_id, avail[post_id]) if post_id in avail else None
            extra = [(i, avail[i]) for i in more_post_ids if i in avail and i != post_id]
            if post and len(extra) != len([i for i in more_post_ids if i != post_id]):
                post = None
            dept = next((d for d in self.dms.departments() if d[0] == dept_id), None)
            if not (group and post and dept):
                return Outcome(NOTFOUND, "组织、岗位或部门已不存在（或组织已停用），没有创建任何账号，请重新发起。")
            todo = [p for p in phones if not self._exists(p)]
            skipped = [p for p in phones if p not in todo]
            what = f"{group.name}/{'+'.join([post[1]] + [n for _i, n in extra])}/{dept[1]}"
            if dry:
                self.audit.log(event="dry_run", detail=f"{what} n={len(todo)}", **base)
                return Outcome(DRY, f"[试运行] 将在 {what} 创建 {len(todo)} 个账号（{'、'.join(todo) or '无'}），"
                                    f"初始密码发到 {email}，未写入 DMS。")
            for i, phone in enumerate(todo):
                self.audit.log(event="attempt", phone=phone, detail=what, **base)          # log BEFORE writing
                try:
                    no = self.dms.next_user_no()
                    uid = self.dms.add_internal_temp(no, phone, [{"groupId": group.group_id,
                                                                  "postList": [post[0]] + [i for i, _n in extra]}],
                                                     [dept[0]], name=name, email=email if form else "", country=country)
                except DmsAuthError:
                    raise
                except DmsError as e:                   # DMS said no: stop here, the owner is told its own words
                    self.audit.log(event="dms_error", phone=phone, detail=str(e), **base)
                    return self._partial(done, todo[i:], skipped, f"创建 {phone} 时 DMS 拒绝：{e.msg or e}", str(e))
                if not email:                              # the form without a mailbox: nowhere to send a password
                    self.audit.log(event="ok", phone=phone, target_user_no=no, detail=what + " (no mailbox)", **base)
                    done.append(f"{phone}（工号 {no}）")
                    continue
                try:
                    self.dms.send_user_pwd(uid, email)
                except DmsAuthError:
                    raise
                except DmsError as e:
                    self.audit.log(event="dms_error", phone=phone, target_user_no=no, detail=f"sendUserPwd: {e}", **base)
                    done.append(f"{phone}（工号 {no}，账号已建，但密码邮件没发出去）")
                    return self._partial(done, todo[i + 1:], skipped,
                                         f"账号 {phone}（工号 {no}）已建，但发送初始密码失败：{e.msg or e}", str(e))
                self.audit.log(event="ok", phone=phone, target_user_no=no, email=email, detail=what, **base)
                done.append(f"{phone}（工号 {no}）")
        except DmsAuthError as e:
            out = self._auth(e, base)
            return Outcome(out.kind, out.text + (f"\n已创建：{'、'.join(done)}" if done else ""), out.owner_note)
        except Exception as e:  # noqa: BLE001 - must reach the owner
            log.exception("unhandled error")
            try:
                self.audit.log(event="error", detail=repr(e), **base)
            except Exception:  # noqa: BLE001
                log.exception("audit also failed")
            return Outcome(ESCALATE, "机器人内部错误，已转人工处理。" + (f"已创建：{'、'.join(done)}" if done else ""), repr(e))
        note = f"\n已跳过（已有账号）：{'、'.join(skipped)}" if skipped else ""
        return Outcome(DONE, f"已在 {what} 创建 {len(done)} 个账号：\n" + "\n".join(f"· {x}" for x in done)
                       + (f"\n初始密码已发到 {email}。{note}" if email else f"\n没填邮箱，没有发初始密码；需要的话到 DMS 查看或重置密码。{note}"))

    def _partial(self, done: list[str], left: list[str], skipped: list[str], why: str, raw: str) -> Outcome:
        lines = [why]
        if done:
            lines.append("已创建：" + "、".join(done))
        if left:
            lines.append("没有处理：" + "、".join(left))
        if skipped:
            lines.append("已跳过（已有账号）：" + "、".join(skipped))
        lines.append("已转人工处理。")
        return Outcome(ESCALATE, "\n".join(lines), f"{why}\nDMS 原文：{raw}\n已创建：{'、'.join(done) or '无'}；没处理：{'、'.join(left) or '无'}")


def confirm_card(plan: Plan, ctx: Ctx, dry: bool, nonce: str) -> dict:
    kind = {2: "车队", 3: "站点"}.get(plan.group.type, "组织")
    posts = "、".join([plan.post_name] + [n for _i, n in plan.more_posts])
    lines = [f"**组织**：{kind} {plan.group.name}", f"**岗位**：{posts}", f"**部门**：{plan.dept_name}"]
    if plan.name:
        lines += [f"**姓名**：{plan.name}", f"**手机**：{plan.phones[0]}", f"**国家编码**：{plan.country}",
                  f"**邮箱**：{plan.email or '（没填，不发初始密码）'}", "**将创建 1 个内部临时工账号**"]
    else:
        lines += [f"**将创建 {len(plan.phones)} 个内部临时工账号**（账号名 = 手机号）：", *[f"· {p}" for p in plan.phones],
                  f"**初始密码发到**：{plan.email}"]
    if plan.exists:
        lines.append("**已有账号，不会创建**：\n" + "\n".join(f"· {x}" for x in plan.exists))
    tail = "⚠️ 创建后无法撤回。确认后写入 DMS。"
    if dry:
        tail = "**【试运行】点确认只预览，不会写入 DMS。**\n" + tail
    card = {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "创建账号"}, "template": "orange"},
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(lines) + "\n\n" + tail}},
                {"tag": "action", "actions": [{
                    "tag": "button", "type": "danger", "text": {"tag": "plain_text", "content": "确认创建"},
                    "value": {"act": "create", "requester": ctx.requester, "gid": plan.group.group_id,
                              "pid": plan.post_id, "did": plan.dept_id, "phones": list(plan.phones),
                              "email": plan.email, "dry": dry, "nonce": nonce, "name": plan.name, "country": plan.country,
                              "more": [i for i, _n in plan.more_posts]}}]}]}
    return with_cancel(card, ctx.requester, "create", nonce)
