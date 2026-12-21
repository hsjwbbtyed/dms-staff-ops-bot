"""Feature: look up an employee by phone number and show a card with what they have now (read-only).

Command: `查询 <手机号>` (also 查看 / 查一下 / query).
Searches external staff (drivers) and internal staff; for each match shows name, employee no, type, status,
the organisations (站点/车队) with their post names, and for internal staff the menu permissions by name.
Nothing is written. A match is only shown when the phone in the detail record agrees with the one asked for.
"""
from __future__ import annotations

import logging
import time

from concurrent.futures import ThreadPoolExecutor

from ..core.audit import Audit
from ..core.dms import STATUS_NAME, DmsAuthError, DmsClient, DmsError, Staff, digits, same_phone
from ..core.outcome import DONE, ESCALATE, INVALID, NOTFOUND, TOKEN_HELP, Ctx, Outcome
from ..core.security import mask_phone
from .fleet_add import KIND, FleetService

log = logging.getLogger(__name__)
FEATURE = "query"
MIN_DIGITS = 6               # a query number may have any length from here (people make up longer test numbers)
MAX_MATCHES = 3              # sections per card
MENU_SYSTEMS = ("业务系统", "站点PDA")      # the menu systems the 查看菜单权限 button shows (others are not shown for now)


class QueryService:
    def __init__(self, dms: DmsClient, audit: Audit):
        self.dms, self.audit = dms, audit
        self._fleet = FleetService(dms, audit, dry_run=True)       # reuse its "organisations + post names" renderer

    def _base(self, ctx: Ctx, **kw) -> dict:
        return dict(feature=FEATURE, requester=ctx.requester, chat_id=ctx.chat_id, message_id=ctx.message_id, **kw)

    # ------------------------------------------------------------------ menus

    # ------------------------------------------------------------------ lookup
    @staticmethod
    def _mask_name(name: str) -> str:
        """First character only ("张三" -> "张*"); a name DMS already masked is kept as it is."""
        return name if "*" in name or len(name) <= 1 else name[0] + "*" * (len(name) - 1)

    def _section(self, kind: str, staff: Staff, detail: dict, phone: str, full: bool = True) -> str:
        internal = kind == "internal"
        mold = {"0": "正式员工", "1": "临时工"}.get(str(detail.get("userMold", staff.mold)), "")
        status = STATUS_NAME.get(str(detail.get("status", staff.status)), "未知")
        lines = [f"**{'内部员工' if internal else '外部员工（司机）'}**",
                 f"**姓名**：{(detail.get('userName') or staff.name_masked) if full else self._mask_name(staff.name_masked or detail.get('userName') or '')}",
                 f"**{'工号' if internal else '员工ID'}**：{staff.job_number or staff.user_no}",
                 f"**手机**：{(detail.get('phoneNumber') or phone) if full else mask_phone(digits(detail.get('phoneNumber') or phone))}",
                 f"**状态**：{status}"]
        if internal and mold:
            lines.append(f"**类型**：{mold}")
        head = "\n".join(lines)
        body = f"**站点 / 组织与岗位**\n{self._fleet._current(detail)}"
        if internal:
            body += f"\n\n**菜单权限**：点下面的「查看菜单权限」按钮（{'、'.join(MENU_SYSTEMS)}）"
        return f"{head}\n\n{body}"

    # ------------------------------------------------------------------ the 查看菜单权限 button (second step, on demand)
    @staticmethod
    def _sys_key(label: str) -> str:
        return "".join(str(label).split()).casefold()

    def menus_card(self, user_id_str: str, who: str) -> tuple[Outcome, dict | None]:
        """The employee's menu permissions as a tree, only the systems in MENU_SYSTEMS and only what is granted: a parent is listed
        when anything under it is (like the ticks in DMS's own 菜单权限 page)."""
        try:
            ids = self.dms.user_menu_ids(user_id_str)
            if ids is None:
                return Outcome(ESCALATE, "读取菜单权限失败（DMS 返回的格式不认识），请到 DMS 页面查看。", "getUserBindMenu shape not recognised"), None
            systems = {self._sys_key(label): (key, label) for key, label in self.dms.menu_systems()}
            blocks: list[str] = []
            for want in MENU_SYSTEMS:
                key_label = systems.get(self._sys_key(want))
                if not key_label:
                    blocks.append(f"**{want}**\n（DMS 里没找到这个菜单系统）")
                    continue
                lines = self._granted_tree(self.dms.menu_tree(key_label[0]), ids)
                n = sum(1 for ln in lines if not ln[1])
                blocks.append(f"**{key_label[1]}**（{n} 项）\n" + ("\n".join(ln[0] for ln in lines) if lines else "无"))
        except DmsAuthError as e:
            return Outcome(ESCALATE, "DMS 登录已失效，已通知管理员，请稍后再试。", f"DMS token 失效/无权限：{e}\n{TOKEN_HELP}"), None
        except DmsError as e:
            log.exception("menus card failed")
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e)), None
        card = _card(blocks, len(blocks), title=f"菜单权限 · {who}")
        return Outcome(DONE, f"{who} 的菜单权限"), card

    def _granted_tree(self, nodes: list[dict], ids: set[int], depth: int = 0) -> list[tuple[str, bool]]:
        """[(indented line, is_container)] of the granted nodes; a node with granted children is shown as a heading."""
        out: list[tuple[str, bool]] = []
        pad = "　" * depth
        for n in nodes or []:
            kids = self._granted_tree(n.get("children") or [], ids, depth + 1)
            mine = int(n["menuId"]) in ids
            if not (mine or kids):
                continue
            name = str(n.get("menuName") or n["menuId"])
            if kids:
                out.append((f"{pad}▸ {name}", True))
                out.extend(kids)
            else:
                out.append((f"{pad}✓ {name}", False))
        return out

    @staticmethod
    def _same(found: str, asked: str) -> bool:
        """The record's number is the one asked for (same rule as everywhere else: dms.same_phone)."""
        return same_phone(found, asked)

    @staticmethod
    def _variants(phone: str) -> list[str]:
        """What to type into DMS's phone box: the number as written, then (11 digits with a leading 1) without the 1."""
        return [phone] + ([phone[1:]] if len(phone) == 11 and phone[0] == "1" else [])

    def _find(self, phone: str) -> list[tuple[str, Staff]]:
        """Both searches at once. The number as written first; a US 1+10 number is retried without its leading 1."""
        for variant in self._variants(phone):
            with ThreadPoolExecutor(max_workers=2) as ex:
                ext = ex.submit(self.dms.search_external_by_phone, variant)
                internal = ex.submit(self.dms.search_internal_by_phone, variant)
                hits = [("external", s) for s in ext.result()] + [("internal", s) for s in internal.result()]
            if hits:
                return hits
        return []

    def _find_job(self, job: str) -> list[tuple[str, Staff]]:
        """An employee number as typed (700001 or GL700001): internal 员工工号 with and without the GL prefix, plus the
        employee number (userNo) of internal and external staff. Every search is exact."""
        bare = job[2:] if job.upper().startswith("GL") else job
        out: dict[str, tuple[str, Staff]] = {}
        calls = [(self.dms.search_internal_by_job_number, "internal", "GL" + bare),
                 (self.dms.search_internal_by_job_number, "internal", bare),
                 (self.dms.search_internal_by_user_no, "internal", bare),
                 (self.dms.search_external_by_user_no, "external", bare)]
        with ThreadPoolExecutor(max_workers=4) as ex:
            futures = [(kind, ex.submit(fn, arg)) for fn, kind, arg in calls]
            for kind, fut in futures:
                for staff in fut.result():
                    out.setdefault(staff.user_id_str, (kind, staff))
        return list(out.values())

    def run(self, raw_phone: str | None, ctx: Ctx, job: str = "", full: bool = True) -> tuple[Outcome, dict | None]:
        """full=False (asker is not an admin / IT member): the card shows the name and phone masked. The phone the
        asker typed is already known to them; what must not leak is the full record of someone they only know by
        employee number."""
        if job:
            out, card = self._run_job(job, ctx, full)
            if card or not raw_phone:
                return out, card                                    # found, or nothing else to try as a phone number
        phone = digits(raw_phone or "")
        if len(phone) < MIN_DIGITS:
            err = (f"手机号 {phone} 只有 {len(phone)} 位，至少要 {MIN_DIGITS} 位，请核对后重发。" if phone
                   else "没有识别到手机号。\n查询支持：手机号 / 工号（GL开头或6位数字）/ 车队（查车队 站点-车队名）。")
            self.audit.log(event="invalid_phone", phone=raw_phone or "", detail=err, **self._base(ctx))
            return Outcome(INVALID, err), None
        base = self._base(ctx, phone=phone)
        sections: list[str] = []
        users: list[str] = []
        buttons: list[tuple[str, str]] = []
        try:
            for kind, staff in self._find(phone):
                detail = self.dms.get_detail(staff.user_id_str)
                if not self._same(detail.get("phoneNumber", ""), phone):
                    continue                                        # fuzzy hit on somebody else
                users.append(staff.user_no)
                if len(sections) < MAX_MATCHES:
                    sections.append(self._section(kind, staff, detail, phone, full))
                    if kind == "internal":
                        buttons.append((staff.job_number or staff.user_no, staff.user_id_str))
        except DmsAuthError as e:
            self.audit.log(event="auth_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 登录已失效，已通知管理员，请稍后再试。", f"DMS token 失效/无权限：{e}\n{TOKEN_HELP}"), None
        except DmsError as e:
            log.exception("DMS error")
            self.audit.log(event="dms_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e)), None
        if not sections:
            self.audit.log(event="not_found", **base)
            if job:                                                 # typed as an employee number: say so, no "check the phone"
                return Outcome(NOTFOUND, f"工号 {job} 没查到（内部员工、外部员工里都没有）。"), None
            return Outcome(NOTFOUND, f"{phone} 不存在（外部和内部员工里都查不到），请核对手机号后重发。"), None
        self.audit.log(event="queried", target_user_no=",".join(users), detail=f"matches={len(users)}", **base)
        return Outcome(DONE, f"{phone} 查到 {len(users)} 人"), _card(sections, len(users), buttons=buttons)


    # ------------------------------------------------------------------ DSP 归属
    def _dsp_section(self, kind: str, staff: Staff, detail: dict, full: bool) -> str:
        internal = kind == "internal"
        who = (detail.get("userName") or staff.name_masked) if full else self._mask_name(staff.name_masked or detail.get("userName") or "")
        status = STATUS_NAME.get(str(detail.get("status", staff.status)), "未知")
        head = (f"**{'内部员工' if internal else '外部员工（司机）'}**　{who}　"
                f"{'工号' if internal else '员工ID'} {staff.job_number or staff.user_no}　{status}")
        groups = {g.group_id: g for g in self.dms.list_groups()}
        fleets, others = [], []
        for vo in detail.get("baseUserGroupsInfoVOS") or []:
            g = groups.get(int(vo["groupId"]))
            if g is None:
                continue
            posts = "、".join(self._fleet._post_names(g, vo.get("postList") or [])) or "无岗位"
            (fleets if g.type == 2 and not internal else others).append((g, posts))
        if internal:
            org = "；".join(f"{g.name}：{p}" for g, p in others) or "无"
            return f"{head}\n内部员工没有 DSP（车队）归属。所属组织：{org}"
        sup: dict = {}
        if fleets:
            try:
                sup = self.dms.group_suppliers([g.name for g, _ in fleets])
            except DmsAuthError:
                raise
            except Exception:                  # the supplier is a nice-to-have; never fail the answer for it
                log.exception("supplier lookup failed")
        if not fleets:
            site = "；".join(f"{g.name}：{p}" for g, p in others)
            return f"{head}\n**没有加入任何 DSP（车队）**" + (f"\n所属{KIND.get(3, '站点')} / 组织：{site}" if site else "")
        lines = [head, f"**所属 DSP（车队）**（{len(fleets)} 个）"]
        for g, posts in fleets:
            s_ = sup.get(g.name.strip().casefold())
            lines.append(f"· **{g.name}**" + (f"（供应商 {s_[1]}）" if s_ else "") + f"：{posts}")
        if others:
            lines.append("**其他组织 / 站点**：" + "；".join(f"{g.name}：{p}" for g, p in others))
        return "\n".join(lines)

    def run_dsp(self, raw_phone: str | None, ctx: Ctx, job: str = "", full: bool = True) -> tuple[Outcome, dict | None]:
        """Which DSP (车队) does this person belong to: by phone or employee number. Read-only."""
        phone = digits(raw_phone or "")
        base = self._base(ctx, phone=phone or job)
        if not job and len(phone) < MIN_DIGITS:
            return Outcome(INVALID, "没有识别到手机号或工号。例：7622379191 属于哪个 DSP"), None
        sections, users = [], []
        try:
            hits = self._find_job(job) if job else self._find(phone)
            for kind, staff in hits:
                detail = self.dms.get_detail(staff.user_id_str)
                if not job and not self._same(detail.get("phoneNumber", ""), phone):
                    continue                                        # fuzzy hit on somebody else
                users.append(staff.user_no)
                if len(sections) < MAX_MATCHES:
                    sections.append(self._dsp_section(kind, staff, detail, full))
        except DmsAuthError as e:
            self.audit.log(event="auth_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 登录已失效，已通知管理员，请稍后再试。", f"DMS token 失效/无权限：{e}\n{TOKEN_HELP}"), None
        except DmsError as e:
            log.exception("DMS error")
            self.audit.log(event="dms_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e)), None
        if not sections:
            self.audit.log(event="not_found", detail="dsp", **base)
            what = f"工号 {job}" if job else phone
            return Outcome(NOTFOUND, f"{what} 没查到（外部、内部员工里都没有）。如果这个账号刚创建，DMS 列表可能还没搜到，过几分钟再试。"), None
        self.audit.log(event="queried", target_user_no=",".join(users), detail=f"dsp, matches={len(users)}", **base)
        return Outcome(DONE, f"查到 {len(users)} 人"), _card(sections, len(users), "DSP 归属")

    def run_name(self, name: str, ctx: Ctx, full: bool = True) -> tuple[Outcome, dict | None]:
        """A person by name, in both 外部员工 (the exact full name) and 内部员工 (the whole name, or a part of it). Each hit is
        checked against its own detail anyway: a server that ignored the filter must never put somebody else's record on
        the card."""
        name = " ".join(name.split())[:60]
        base = self._base(ctx, phone=name)
        if len(name) < 2:
            return Outcome(INVALID, "请写姓名，如：查名字 John Smith（内部员工可以只写姓名的一部分）。"), None
        want = _norm_name(name)
        sections: list[str] = []
        users: list[str] = []
        buttons: list[tuple[str, str]] = []
        maybe_more = False
        try:
            for staff in self.dms.search_external_by_name(name):
                detail = self.dms.get_detail(staff.user_id_str)
                if _norm_name(detail.get("userName")) != want:
                    continue
                users.append(staff.user_no)
                if len(sections) < MAX_MATCHES:
                    sections.append(self._section("external", staff, detail, "", full))
            internal = self.dms.search_internal_by_name(name)
            maybe_more = len(internal) >= 10
            for staff in internal:
                detail = self.dms.get_detail(staff.user_id_str)
                have = _norm_name(detail.get("userName"))
                if not all(tok in have for tok in want.split()):           # every typed word must be in the real name
                    continue
                users.append(staff.user_no)
                if len(sections) < MAX_MATCHES:
                    sections.append(self._section("internal", staff, detail, "", full))
                    buttons.append((staff.job_number or staff.user_no, staff.user_id_str))
        except DmsAuthError as e:
            self.audit.log(event="auth_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 登录已失效，已通知管理员，请稍后再试。", f"DMS token 失效/无权限：{e}\n{TOKEN_HELP}"), None
        except DmsError as e:
            log.exception("DMS error")
            self.audit.log(event="dms_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e)), None
        if not sections:
            self.audit.log(event="not_found", detail="by name", **base)
            return Outcome(NOTFOUND, f"外部、内部员工里都没有叫「{name}」的人（外部员工要写完整姓名，内部员工可以写一部分；大小写不限）。"
                                     "也可以直接用手机号或工号查。"), None
        self.audit.log(event="queried", target_user_no=",".join(users), detail=f"by name, matches={len(users)}", **base)
        card = _card(sections, len(users), buttons=buttons)
        if maybe_more or len(users) > MAX_MATCHES:
            card["elements"].append({"tag": "note", "elements": [{"tag": "plain_text", "content":
                                     "名字比较常见，可能还有别人没显示；请写完整姓名，或直接用手机号 / 工号查。"}]})
        return Outcome(DONE, f"「{name}」查到 {len(users)} 人"), card

    def _run_job(self, job: str, ctx: Ctx, full: bool = True) -> tuple[Outcome, dict | None]:
        base = self._base(ctx, phone=job)
        sections: list[str] = []
        users: list[str] = []
        buttons: list[tuple[str, str]] = []
        try:
            for kind, staff in self._find_job(job):
                detail = self.dms.get_detail(staff.user_id_str)
                users.append(staff.user_no)
                if len(sections) < MAX_MATCHES:
                    sections.append(self._section(kind, staff, detail, "", full))
                    if kind == "internal":
                        buttons.append((staff.job_number or staff.user_no, staff.user_id_str))
        except DmsAuthError as e:
            self.audit.log(event="auth_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 登录已失效，已通知管理员，请稍后再试。", f"DMS token 失效/无权限：{e}\n{TOKEN_HELP}"), None
        except DmsError as e:
            log.exception("DMS error")
            self.audit.log(event="dms_error", detail=str(e), **base)
            return Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e)), None
        if not sections:
            self.audit.log(event="not_found", detail="employee number", **base)
            return Outcome(NOTFOUND, f"工号 {job} 没查到（内部员工、外部员工里都没有）。"), None
        self.audit.log(event="queried", target_user_no=",".join(users), detail=f"by employee number, matches={len(users)}", **base)
        return Outcome(DONE, f"员工号 {job} 查到 {len(users)} 人"), _card(sections, len(users), buttons=buttons)


def _norm_name(x: str) -> str:
    return " ".join(str(x or "").split()).casefold()


def _card(sections: list[str], total: int, title: str = "员工权限查询", buttons: list[tuple[str, str]] | None = None) -> dict:
    elements: list[dict] = []
    for i, s in enumerate(sections):
        if i:
            elements.append({"tag": "hr"})
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": s}})
    if total > len(sections):
        elements.append({"tag": "note", "elements": [{"tag": "plain_text", "content": f"另有 {total - len(sections)} 人未显示"}]})
    if buttons:                                   # one 查看菜单权限 per internal employee on the card (the id is DMS's own encrypted one)
        elements.append({"tag": "action", "actions": [
            {"tag": "button", "type": "default",
             "text": {"tag": "plain_text", "content": "查看菜单权限" + (f"（{who}）" if len(buttons) > 1 else "")},
             "value": {"act": "query_menus", "uid": uid, "who": who, "ts": time.time()}} for who, uid in buttons]})
    return {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": title}, "template": "blue"},
            "elements": elements}
