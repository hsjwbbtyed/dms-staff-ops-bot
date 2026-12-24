"""Lark wiring: events -> router -> features; confirm-card callback; owner escalation."""
from __future__ import annotations

import dataclasses
import json
import os
import logging
import re
import unicodedata
import threading
import traceback
import contextvars
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx
import lark_oapi as lark
from lark_oapi.event.callback.model.p2_card_action_trigger import (
    P2CardActionTrigger, P2CardActionTriggerResponse)

from .config import Config, FeatureCfg
from .core.audit import Audit
from .core.card import CANCEL_ACT, cancelled_card
from .core.chats import ChatRegistry
from .core.dms import INTERNAL, STATUS_NAME, DmsAuthError, DmsClient
from .core.lark import SILENT, Lark
from .core.sentlog import SentLog
from .core.outcome import CHOOSE, CONFIRM, DENIED, DONE, DRY, ESCALATE, INVALID, NOOP, NOTFOUND, TOKEN_HELP, Ctx, Outcome
from .core.lark_names import resolve_at_names
from .core.security import RateLimiter, check_access, looks_like_phone, mask_phone, strip_mentions, validate_phone
from .features.change_phone import ChangePhoneService, Plan as ChangePlan, confirm_card as change_phone_card
from .features.create_staff import CreateService
from .features.create_staff import confirm_card as create_card
from .core.progress import Progress
from .features.bulk_resign import BulkResignService, confirm_card as bulk_resign_card
from .features.fleet_add import swap_batch_card
from .features.create_employee import CreateEmployeeService, confirm_card as create_emp_card
from .features.create_external import CreateExternalService, confirm_card as create_ext_card
from .features.reset_pwd import RESET_NEED_EMAIL, ResetService, choice_card, confirm_card
from .features.fleet_add import BatchPlan, FleetService, InternalOnly, MultiPlan, PICK, PIN, StaffChoice, SwapChoice, FleetSuggest
from .features.fleet_add import confirm_card as fleet_card
from .features.fleet_add import confirm_card_multi as fleet_multi_card
from .features.fleet_add import confirm_card_batch as fleet_batch_card
from .core.tasks import TaskBackup
from .core.undo import UndoStore
from .features.undo import UndoService
from .features.menu_grant import USAGE as grant_usage
from .features.menu_grant import REMOVE_USAGE as grant_rm_usage
from .features.menu_grant import MenuGrantService
from .features.query import QueryService
from .features.menu_grant import confirm_card as grant_card
from .features.menu_grant import choice_card as grant_choice_card
from .features.menu_grant import confirm_card_multi as grant_card_multi
from .alerts import OwnerAlerts
from .timeutil import ET, fmt, now_utc
from .features.multi_delivery import MultiDeliveryService
from .features.multi_delivery import confirm_card as multi_card, confirm_card_batch as multi_batch_card
from .features.status import StatusService
from .features.driver_first import DriverFirstService, confirm_card as driver_first_card
from .features.internal_posts import InternalPostService, MultiOrgPlan, confirm_card as internal_post_card, confirm_card_multi as internal_multi_card
from .features.status import confirm_card_batch as status_batch_card
from .features.status import confirm_card as status_card
from .router import (off_topic, MULTI, _squash, MAX_QUERY_TARGETS, CHANGE_PHONE, CREATE, CREATE_EXT, FLEET_SWAP, DRIVER_FIRST, CHANGE_PHONE_CONFIRM, FLEET, FLEET_BATCH, FLEET_MULTI, FLEET_REMOVE, GRANT, HELP_CMD, MENU_CMD, MENU_ITEMS, RECALL_MSG, HELP_LINES, HELP_EN, MENU_FORMS, OPTIONAL_FIELDS, QUERY, QUERY_ORG, QUERY_SITE, RESET, UNDO, STATUS, CREATE_EMP, BULK_RESIGN,
                     UNKNOWN, Route, help_text, route)

log = logging.getLogger(__name__)

# route.feature / card act -> the feature key used by BOT_OPEN_FEATURES and the help text
_WORKING: contextvars.ContextVar = contextvars.ContextVar("working_cards", default=[])     # ids of the 「正在处理」 cards of this message
_CUR_TEXT: contextvars.ContextVar[str] = contextvars.ContextVar("cur_text", default="")
_CUR_WHO: contextvars.ContextVar[tuple] = contextvars.ContextVar("cur_who", default=("", ""))      # (requester open_id, chat_id) of the message being handled
_KEY = {BULK_RESIGN: "status", STATUS: "status", RESET: "reset", GRANT: "grant", FLEET: "fleet", FLEET_BATCH: "fleet", FLEET_REMOVE: "fleet", FLEET_MULTI: "fleet", FLEET_SWAP: "fleet", DRIVER_FIRST: "fleet", MULTI: "fleet", QUERY: "query", QUERY_ORG: "query", QUERY_SITE: "query", UNDO: "fleet",
        CHANGE_PHONE: "change_phone", CHANGE_PHONE_CONFIRM: "change_phone", CREATE: "create", CREATE_EXT: "create", CREATE_EMP: "create"}
# a command word with nothing after it ("转车队", "离职", "查") opens the same form card as its menu button
_BARE_FORM = {(CREATE_EMP, False): "create_emp", (QUERY, False): "query", (FLEET, False): "fleet", (FLEET_REMOVE, False): "fleet", (FLEET_SWAP, False): "fleet_swap",
              (STATUS, False): "status", (RESET, False): "reset", (CHANGE_PHONE, False): "change_phone",
              (GRANT, False): "grant", (GRANT, True): "grant_rm", (CREATE, False): "create"}
_ACT_KEY = {"change_phone": "change_phone", "staff_pick": "fleet", "grant_pick": "grant", "grant_multi": "grant", "grant_rm": "grant", "undo": "fleet", "reset": "reset", "grant": "grant", "fleet": "fleet", "fleet_batch": "fleet", "internal_post": "fleet", "status_batch": "status", "fleet_rm": "fleet", "fleet_multi": "fleet", "fleet_swap": "fleet", "swap_batch": "fleet", "driver_first": "fleet", "multi": "fleet", "multi_batch": "fleet",
            "status": "status", "bulk_resign": "status", "create": "create", "create_ext": "create", "create_emp": "create", "create_hub": "create", "create_kind": "create"}
ADMIN_ONLY = "这个功能需要管理员权限。"
NEVER_OPEN = frozenset({"grant", "grant_rm"})            # 菜单权限 (加/减): only BOT_ALLOWED_OPEN_IDS / the owner, even if BOT_OPEN_FEATURES lists it
IT_ONLY = frozenset({"reset", "status", "create", "create_ext", "create_emp", "create_hub"})      # only the owner and the IT group (RESET_IT_*), whatever BOT_OPEN_FEATURES says


class _BoundedSet:
    """A set that forgets its oldest entries (message ids Lark may redeliver): never grows without limit."""

    def __init__(self, limit: int = 5000):
        self._d: dict[str, None] = {}
        self._limit = limit

    def __contains__(self, k: str) -> bool:
        return k in self._d

    def add(self, k: str) -> None:
        self._d[k] = None
        if len(self._d) > self._limit:
            for old in list(self._d)[: self._limit // 2]:
                self._d.pop(old, None)


class _MarkSet:
    """Card keys already executed / cancelled. Kept in memory AND in audit.db, so a restart does not let an old card run twice."""

    def __init__(self, audit, kind: str):
        self._audit, self._kind, self._mem = audit, kind, set()

    def __contains__(self, k: str) -> bool:
        if k in self._mem:
            return True
        try:
            hit = self._audit.has_mark(self._kind, k)
        except Exception:  # noqa: BLE001 - a broken store must not stop the bot; the memory set still works
            log.exception("could not read the %s marks", self._kind)
            return False
        if hit:
            self._mem.add(k)
        return hit

    def add(self, k: str) -> None:
        self._mem.add(k)
        try:
            self._audit.add_mark(self._kind, k)
        except Exception:  # noqa: BLE001
            log.exception("could not store the %s mark", self._kind)


class StaffOpsBot:
    def __init__(self, cfg: Config, dms: DmsClient, audit: Audit, lark_api: Lark | None = None):
        self.cfg, self.dms, self.audit = cfg, dms, audit
        self.lark = lark_api or Lark(cfg)
        self.status = StatusService(dms, audit, cfg.status.dry_run)
        self.multi = MultiDeliveryService(dms, audit, cfg.fleet.dry_run)
        self.reset = ResetService(dms, audit, dry_run=cfg.reset.dry_run,
                                  internal_enabled=cfg.internal_enabled,
                                  email_domains=cfg.reset_email_domains,
                                  employee_no_of=self.lark.employee_no,
                                  profile_email_of=self.lark.profile_email,
                                  email_map=cfg.reset_email_map,
                                  target_email_domains=cfg.reset_target_email_domains)
        self.grant = MenuGrantService(dms, audit, cfg.grant.dry_run)
        self.fleet = FleetService(dms, audit, cfg.fleet.dry_run)
        self.query = QueryService(dms, audit)
        self.undo_store = UndoStore(cfg.audit_db_path)      # snapshots taken before every change (撤回)
        self.status.undo = self.fleet.undo = self.multi.undo = self.undo_store
        self.task_backup = TaskBackup(dms, cfg.audit_db_path)   # his tasks are copied before he loses a 车队/岗位 or goes 离职
        self.status.tasks = self.fleet.tasks = self.task_backup
        self.undo = UndoService(dms, audit, self.undo_store, dry_run=cfg.fleet.dry_run,
                                dry_features={"status": cfg.status.dry_run})   # an undo is a write: dry-run features never write
        self.sentlog = SentLog(cfg.audit_db_path)        # what we sent, for 撤回消息
        try:
            self.lark.sentlog = self.sentlog
        except Exception:  # noqa: BLE001
            pass
        self.chats = ChatRegistry(cfg.audit_db_path)      # groups the bot is in (open to anyone for cfg.open_features)
        self.change_phone = ChangePhoneService(dms, audit, dry_run=cfg.change_phone.dry_run)
        self.driver_first = DriverFirstService(self.fleet, cfg.fleet.dry_run)
        self.internal_posts = InternalPostService(dms, audit, self.fleet, cfg.fleet.dry_run)
        self.fleet.internal = self.internal_posts          # a batch line may name an internal employee (admins only)
        self.create_ext = CreateExternalService(dms, audit, self.fleet, dry_run=cfg.create.dry_run,
                                                email_domains=cfg.reset_email_domains,
                                                target_email_domains=cfg.reset_target_email_domains)
        self.create = CreateService(dms, audit, self.fleet, dry_run=cfg.create.dry_run,
                                    email_domains=cfg.reset_email_domains,
                                    target_email_domains=cfg.reset_target_email_domains)
        self.bulk_resign = BulkResignService(dms, audit, dry_run=cfg.status.dry_run)
        self.create_emp = CreateEmployeeService(dms, audit, self.fleet, self.create, dry_run=cfg.create.dry_run)
        audit.identify = getattr(self.lark, "identity", None)
        self.limiter = RateLimiter(cfg.rate_limit_count, cfg.rate_limit_window_s)
        self.version = ""                    # git commit, set by main.py (shown in the start-up message)
        self.alerts = OwnerAlerts(self.lark.dm_owner, cfg.alert_window_s, cfg.alert_digest_s,
                                  describe=lambda oid, cid: f"{self.lark.user_name(oid) or oid} · {self.lark.chat_label(cid)}")
        self._pool = ThreadPoolExecutor(max_workers=8)
        self._slow_pool = ThreadPoolExecutor(max_workers=2)   # slow DMS fan-out (the create form) never blocks normal messages
        self._seen = _BoundedSet()          # Lark may redeliver events (bounded: forgets the oldest)
        self._group_ids: set[str] = set()   # groups seen in the bot's group list (so a click there is never taken for the owner's DM)
        self._owner_dms: set[str] = self.chats.owner_dms()   # chat ids of the owner's private chat with the bot (kept in the db: survives restarts)
        self._undo_ids: dict[str, str] = {}   # 撤回加权限 card nonce -> menu ids that add created (kept apart from _picks)
        self._picks: dict[str, str] = {}    # pick-card nonce -> the command text to re-run for the person tapped
        self._busy: dict = {}                        # running card jobs (token -> label), see _publish_busy
        self._busy_lock = threading.Lock()
        self._done = _MarkSet(audit, "done")        # card clicks already executed (also in audit.db: survives a restart)
        self._cancelled = _MarkSet(audit, "cancelled")   # cards the requester cancelled (also in audit.db)
        self._lock = threading.Lock()

    def _fcfg(self, feature: str) -> FeatureCfg:
        if feature in (STATUS, BULK_RESIGN):
            return self.cfg.status
        if feature == GRANT:
            return self.cfg.grant
        if feature in (FLEET, FLEET_BATCH, FLEET_REMOVE, FLEET_MULTI, FLEET_SWAP, DRIVER_FIRST, UNDO, MULTI):
            return self.cfg.fleet
        if feature in (QUERY, QUERY_ORG, QUERY_SITE):
            return self.cfg.query
        if feature in (CHANGE_PHONE, CHANGE_PHONE_CONFIRM):
            return self.cfg.change_phone
        if feature in (CREATE, CREATE_EXT, CREATE_EMP):
            return self.cfg.create
        return self.cfg.reset

    # ------------------------------------------------------------------ message event
    def on_message(self, data) -> None:
        msg = data.event.message
        if msg.message_type != "text":
            self._log_incoming(data, with_text=False)
            return
        age_s = self._age_s(msg)
        if age_s is not None and self.cfg.max_event_age_s > 0 and age_s > self.cfg.max_event_age_s:
            self._log_incoming(data, with_text=False)
            self._stale(data, age_s)
            return
        handle = self._should_handle(data)
        self._log_incoming(data, with_text=handle)          # other people's words are never written to the log
        if not handle:
            return
        with self._lock:
            if msg.message_id in self._seen:
                return
            self._seen.add(msg.message_id)
        sender = data.event.sender.sender_id.open_id
        if msg.chat_type == "p2p" and self.cfg.owner_open_id and sender.lower() == self.cfg.owner_open_id.lower():
            if msg.chat_id not in self._owner_dms:
                self.chats.add_owner_dm(msg.chat_id)
            self._owner_dms.add(msg.chat_id)                 # the owner's own DM with the bot (card clicks there carry this chat_id)
        self.sentlog.record_inbound(msg.message_id, sender)
        me = self.lark.bot_open_id()
        auto = msg.chat_type != "p2p" and me not in [getattr(getattr(m, "id", None), "open_id", None) for m in (msg.mentions or [])]
        others = tuple((m.key, m.id.open_id) for m in (msg.mentions or [])
                       if getattr(m, "key", None) and getattr(getattr(m, "id", None), "open_id", None) and m.id.open_id != me)
        self._pool.submit(self._handle, Ctx(sender, msg.chat_id, msg.message_id, private=msg.chat_type == "p2p",
                                            parent_id=getattr(msg, "parent_id", "") or "", auto=auto, mentions=others),
                          json.loads(msg.content).get("text", ""))

    @staticmethod
    def _age_s(msg) -> float | None:
        created = getattr(msg, "create_time", None)
        return time.time() - int(created) / 1000 if created else None

    def _sender_allowed(self, open_id: str) -> bool:
        """Who the bot answers at all, DM or group (fail-closed): BOT_ALLOWED_OPEN_IDS, or the owner when that list is
        empty. BOT_OPEN_TO_ALL=true makes an empty list mean "anyone" (the per-feature chat whitelists still apply)."""
        if not open_id:
            return False
        allowed = self.cfg.bot_allowed_open_ids
        if self.cfg.open_to_all:
            return not allowed or open_id.lower() in allowed
        allowed = allowed or ([self.cfg.owner_open_id.lower()] if self.cfg.owner_open_id else [])
        return open_id.lower() in allowed

    def _allow_list(self) -> list[str]:
        """BOT_ALLOWED_OPEN_IDS, or just the owner when that list is empty (the same rule as `_sender_allowed`), so
        TRUSTED_ANY_CHAT also works when only OWNER_OPEN_ID is set."""
        c = self.cfg
        if c.bot_allowed_open_ids or c.open_to_all or not c.owner_open_id:
            return list(c.bot_allowed_open_ids)
        return [c.owner_open_id.lower()]

    def _features_on(self, open_id: str = "") -> set[str]:
        c = self.cfg
        on = {k for k, f in (("query", c.query), ("query_site", c.query), ("fleet", c.fleet), ("fleet_swap", c.fleet), ("driver_first", c.fleet), ("undo", c.fleet), ("grant", c.grant), ("grant_rm", c.grant), ("reset", c.reset),
                             ("status", c.status), ("change_phone", c.change_phone), ("create", c.create), ("create_ext", c.create), ("create_emp", c.create), ("create_hub", c.create),
                             ) if f.enabled}
        if open_id and not self._sender_allowed(open_id):          # everyone else sees only what is open to them
            opened = set(c.open_features) - NEVER_OPEN
            if "query" in opened:
                opened |= {"query_site"}
            if "fleet" in opened:                                   # 换车队 and 撤回 are part of 添加/移除岗位 (same access key)
                opened |= {"fleet_swap", "driver_first", "undo"}
            on &= (opened - IT_ONLY) | (IT_ONLY if self._it_member(open_id) else set())
            if self._reset_person(open_id):
                on |= {"reset"} & {k for k, f in (("reset", c.reset),) if f.enabled}
        if open_id:                                                # 创建账号 / 创建外部员工: the owner and the IT group only
            on -= self.CREATE_KEYS
            if self._create_admin(open_id):
                on |= {k for k in self.CREATE_KEYS if c.create.enabled}
        if open_id:                                                # 加/减菜单权限 buttons only for the owner / GRANT_ALLOWED_OPEN_IDS / GRANT_ADMIN_CHAT_IDS
            on -= NEVER_OPEN
            if self._grant_admin(open_id) and (self._sender_allowed(open_id) or self._grant_member(open_id)):
                on |= {k for k in NEVER_OPEN if c.grant.enabled}
        return on | {"recall_msg"}

    def _help(self, open_id: str = "", private: bool = False) -> str:
        return help_text(self._features_on(open_id), private=private and (self._sender_allowed(open_id) or self._grant_member(open_id)))

    def _menu_card(self, ctx: Ctx) -> dict:
        on = self._menu_features(ctx.requester)
        els = [{"tag": "div", "text": {"tag": "plain_text", "content": "请选择要办的事 · Pick what you need (a button shows how to send the command):"}}]
        for k, (label, _usage) in MENU_ITEMS.items():
            if k in self.CREATE_SUB:                      # the three create buttons are one: 创建账号, then pick the type
                continue
            if k in on and (self._grant_room(ctx.private, ctx.requester) or k not in ("grant", "grant_rm")):
                els.append({"tag": "action", "actions": [{
                    "tag": "button", "type": "primary" if k == "query" else "default",
                    "text": {"tag": "plain_text", "content": label},
                    "value": {"act": "menu_pick", "requester": ctx.requester, "key": k, "private": ctx.private}}]})
        els.append({"tag": "action", "actions": [{
            "tag": "button", "type": "default", "text": {"tag": "plain_text", "content": "📖 查看全部指令 · All commands (text)"},
            "value": {"act": "menu_pick", "requester": ctx.requester, "key": "help", "private": ctx.private}}]})
        els.append({"tag": "note", "elements": [{"tag": "plain_text", "content":
                    "点按钮只显示用法，不会修改任何数据；真正修改前都会先弹确认卡。发「帮助」或 help、/h 看完整说明。\nButtons only show how to use a feature and change nothing; every change asks you to confirm first. Type help or /h for the full guide."}]})
        return {"config": {"wide_screen_mode": True},
                "header": {"title": {"tag": "plain_text", "content": "DMS 员工运维：功能菜单 · DMS Staff Ops: Menu"}, "template": "blue"},
                "elements": els}

    def _on_menu_pick(self, value: dict, clicker: str, chat_id: str, card_msg: str, toast) -> P2CardActionTriggerResponse:
        key = value.get("key")
        if key not in MENU_ITEMS and key != "help":
            return toast("error", "未知操作")
        if clicker != value.get("requester"):
            return toast("error", "这是别人的菜单，请自己发「菜单」。 This is someone else's menu; send \"menu\" yourself.")
        if key == "help":                                   # the full typed-command list, same text as 帮助
            if not self.limiter.allow(clicker):
                return toast("error", "操作过于频繁，请稍后再试。")
            self._submit(self._pool, self._safe_reply, card_msg, self._help(clicker, bool(value.get("private"))))
            return toast("info", "完整指令清单已发到对话里。 The full command list was sent to the chat.")
        if key not in ("recall_msg", "reset"):              # reset: anybody may open it; the command itself decides / routes
            fcfg = self._menu_fcfg(key)
            denied = self._access(fcfg, chat_id, clicker, _ACT_KEY.get(key, key))
            if denied or not fcfg.enabled or key not in self._features_on(clicker):
                return toast("error", denied or "该功能暂未开通，或你没有使用权限。")
        elif key == "reset" and not self.cfg.reset.enabled:
            return toast("error", "该功能暂未开通。")
        if not self.limiter.allow(clicker):
            return toast("error", "操作过于频繁，请稍后再试。")
        label, usage = MENU_ITEMS[key]
        if key == "create_hub":
            self._submit(self._pool, self._send_create_hub, chat_id, card_msg, clicker, bool(value.get("private")))
            return toast("info", "请在下面的卡片里选类别。 Please pick a type in the card below.")
        if key == "create_ext":
            self._submit(self._pool, self._send_ext_form, chat_id, card_msg, clicker, bool(value.get("private")))
            return toast("info", "请在下面的卡片里填写。 Please fill in the card below.")
        if key == "create":                        
            self._submit(self._slow_pool, self._send_create_form, chat_id, card_msg, clicker, bool(value.get("private")))
            return toast("info", "请在下面的卡片里填写。 Please fill in the card below.")
        if key in MENU_FORMS:                              # a form to fill in; the typed command stays available
            self._submit(self._pool, self._send_form, chat_id, card_msg, clicker, key, bool(value.get("private")))
            return toast("info", "请在下面的卡片里填写。 Please fill in the card below.")
        self._submit(self._pool, self._safe_reply, card_msg, f"【{label}】\n{HELP_LINES.get(key, '')}\n{HELP_EN.get(key, '')}\n\n发给我：@我 + 上面任一写法（< > 里换成真实内容）。常用写法 / Send me: @me + any form above (replace < > with real values). Examples:\n{usage}")
        return toast("info", "用法已发到对话里。 Usage sent to the chat.")

    def _dept_options(self) -> list[tuple[str, str]]:
        """The department drop-down: EXACTLY the six 大区 (NE, FL, GL, WE, MS, TX Team), in that order, with the live id when the account
        sees them and the HAR id otherwise. Stations / "… Sorting Management" below them are typed in the second box. [(label, deptId)]"""
        live = {str(name).strip().casefold(): str(did) for did, name, _p in self.create.dms.dept_paths_cached()}
        return [(name, live.get(name.casefold(), str(did))) for name, did in self.create.dms.REGION_DEPTS]

    def _send_form(self, chat_id: str, card_msg: str, requester: str, key: str, private: bool) -> None:
        title, fields, _tpl = MENU_FORMS[key]
        opt = OPTIONAL_FIELDS.get(key, set())
        els = []
        for name, label, hint in fields:
            lab = {"tag": "plain_text", "content": label}
            if isinstance(hint, tuple):
                els.append({"tag": "select_static", "name": name, "required": True,
                            "placeholder": {"tag": "plain_text", "content": label}, "initial_option": hint[0][1],
                            "options": [{"text": {"tag": "plain_text", "content": t}, "value": v} for t, v in hint]})
            else:
                els.append({"tag": "input", "name": name, "required": name not in opt, "label": lab, "label_position": "top",
                            "placeholder": {"tag": "plain_text", "content": hint or label}, "max_length": 200})
        if key == "create_emp":                                # 部门: a drop-down of the big groups + an optional typed box for deeper ones
            try:
                opts = self._dept_options()
            except Exception:  # noqa: BLE001 - the drop-down is a convenience; typing the name still works
                log.exception("department list failed; the card will take a typed department")
                opts = []
            if opts:
                i = next(n for n, e in enumerate(els) if e.get("name") == "dept")
                els[i] = {"tag": "select_static", "name": "dept", "required": False,
                          "placeholder": {"tag": "plain_text", "content": "部门（点开选大类，如 NE Team）· Department (pick a group, e.g. NE Team)"},
                          "options": [{"text": {"tag": "plain_text", "content": t}, "value": v} for t, v in opts]}
                els.insert(i + 1, {"tag": "input", "name": "dept_text", "required": False,
                                   "label": {"tag": "plain_text", "content": "更具体的部门（可选）· A more specific department (optional)"},
                                   "label_position": "top", "max_length": 200,
                                   "placeholder": {"tag": "plain_text", "content": "要更具体就手写，如 JFK；不写就用上面选的 · type it for a deeper one, e.g. JFK"}})
        els.append({"tag": "button", "name": "submit", "action_type": "form_submit", "type": "primary",
                    "text": {"tag": "plain_text", "content": "提交 Submit"},
                    "value": {"act": "menu_form", "requester": requester, "key": key, "private": private, "qid": card_msg}})
        typed = HELP_LINES.get(key, "").split("\n")[0]
        card = {"config": {"wide_screen_mode": True},
                "header": {"title": {"tag": "plain_text", "content": title}, "template": "blue"},
                "elements": [{"tag": "form", "name": "f", "elements": els},
                             {"tag": "note", "elements": [{"tag": "plain_text", "content":
                              "提交后机器人会先核对，需要确认的会再弹确认卡，你确认后才会真正修改。\nAfter you submit, the bot checks first; anything that changes data shows a confirm card, and nothing is changed until you confirm."
                              + (f"\n熟悉的话也可以直接发指令 / Or type the command: {typed.lstrip('· ')}" if typed else "")}]}]}
        try:
            self.lark.send(chat_id, "interactive", card)
        except Exception:  # noqa: BLE001
            log.exception("menu form failed")

    def _on_menu_form(self, value: dict, form: dict, clicker: str, chat_id: str, card_msg: str, toast) -> P2CardActionTriggerResponse:
        key = value.get("key")
        if key not in MENU_FORMS:
            return toast("error", "未知操作")
        if clicker != value.get("requester"):
            return toast("error", "只有发起人本人可以提交。")
        if key == "recall_msg":                          # open to everyone who can see the menu; _recall_messages limits what each may delete
            n = " ".join(str((form or {}).get("n") or "").split())
            if not n.isdigit() or not 1 <= int(n) <= self.RECALL_MAX:
                return toast("error", f"请填 1 到 {self.RECALL_MAX} 之间的数字。")
            if not self.limiter.allow(clicker):
                return toast("error", "操作过于频繁，请稍后再试。")
            ctx = Ctx(clicker, chat_id, card_msg, private=bool(value.get("private")))
            self._submit(self._pool, self._recall_messages, ctx, int(n), frozenset({card_msg}))   # the card itself is not one of "the messages above"
            return toast("info", f"正在撤回最近的 {n} 条…")
        if key == "reset":
            if not self.cfg.reset.enabled:
                return toast("error", "该功能暂未开通。")
        else:
            fcfg = self._menu_fcfg(key)
            denied = self._access(fcfg, chat_id, clicker, _ACT_KEY.get(key, key))
            if denied or not fcfg.enabled or key not in self._features_on(clicker):
                return toast("error", denied or "该功能暂未开通，或你没有使用权限。")
        _title, fields, tpl = MENU_FORMS[key]
        opt = OPTIONAL_FIELDS.get(key, set())
        vals: dict[str, str] = {}
        for name, label, hint in fields:
            raw = str((form or {}).get(name) or "").strip()[:500]      # the input box limits length only in the client
            if key == "create_emp" and name == "dept":          # drop-down id OR the typed box (typed wins); one of them is needed
                typed = " ".join(str((form or {}).get("dept_text") or "").split())[:300]
                if raw.isdigit() and not typed:
                    raw = next((n for did, n, _p in self.create.dms.dept_paths_cached() if str(did) == raw), "")
                raw = typed or raw
                if not raw:
                    return toast("error", "请选部门，或在「更具体的部门」里手写。")
            if isinstance(hint, tuple) and raw not in [v for _t, v in hint]:
                return toast("error", f"请选择「{label}」。")
            if not raw and name not in opt:
                return toast("error", f"请填写「{label}」。")
            if key == "query":
                # "779-703-4353" / "779 703 4353" / "(779) 703-4353" are ONE number; commas, spaces between numbers separate them
                vals[name] = "\n".join(_squash(raw.replace("，", " ").replace(",", " ").replace("、", " ")).split())
            elif name == "phones":                              # 手机号/工号: spaces, commas or 、 between them
                vals[name] = " ".join(re.sub(r"[,，、;；]", " ", unicodedata.normalize("NFKC", raw)).split())     # full-width digits / commas too
            else:
                vals[name] = " ".join(raw.split())
        if not self.limiter.allow(clicker):
            return toast("error", "操作过于频繁，请稍后再试。")
        if key == "status":                       # ONE box: one number = one person, several = a batch; filters without a number = bulk resign
            who = _squash(unicodedata.normalize("NFKC", str((form or {}).get("phone") or "")).replace("，", " ").replace("、", " ")
                          .replace(";", " ").replace("；", " ").replace(",", " "))
            if not any(ch.isdigit() for ch in who):             # no number at all: "类型=临时工 组织=EWR Sorting Management 姓名开头=EWR"
                if vals["op"] != "离职":
                    return toast("error", "复职请填手机号或工号。")
                if not self._create_admin(clicker):
                    return toast("error", "按条件批量离职只有管理员可以用。")
                tpl = "批量离职 " + " ".join(who.split())
            else:
                tpl = "{op} " + " ".join(who.split()).replace("{", "").replace("}", "")
        text = " ".join(tpl.format(**vals).split()) if key != "query" else tpl.format(**vals)
        ctx = Ctx(clicker, chat_id, card_msg, private=bool(value.get("private")))
        if key == "query":                      # words without a number (BPT-KRV) are 车队名称: "does this fleet exist?"
            toks = vals["id"].split()
            fleets = [w for w in toks if len(re.sub(r"\D", "", w)) < 5 and not re.fullmatch(r"(?i)gl\d{4,9}", w)]
            if fleets:
                nums = [w for w in toks if w not in fleets]
                texts = ([f"查 {' '.join(nums)}"] if nums else []) + [f"查车队 {' '.join(fleets)}"]
                for t in texts:
                    self._pool.submit(self._handle, ctx, t)
                return toast("info", "已提交，请看下面的回复。")
        self._pool.submit(self._handle, ctx, text)
        return toast("info", "已提交，请看下面的回复。")

    # ---- 创建临时工账号: ONE card. 组织 / 岗位 are typed (grey hints; DMS-side matching is forgiving), 部门 is a dropdown of
    # the DMS department tree. A name that does not match sends the same card back with what was typed kept.
    _CARD_BUDGET = 15000          # the department dropdown; the whole card must stay under _CARD_TOTAL (Feishu's limit is ~30 KB)
    _CARD_TOTAL = 26000

    def _create_card(self, els: list, note: str) -> dict:
        return {"config": {"wide_screen_mode": True},
                "header": {"title": {"tag": "plain_text", "content": "创建临时工账号 · Create temp-worker account"}, "template": "blue"},
                "elements": [{"tag": "form", "name": "f", "elements": els},
                             {"tag": "note", "elements": [{"tag": "plain_text", "content": note}]}]}

    def _send_create_form(self, chat_id: str, card_msg: str, requester: str, private: bool,
                          keep: dict | None = None, hint: str = "") -> None:
        keep = keep or {}
        try:
            try:
                depts = self._dept_options()
            except Exception:  # noqa: BLE001 - the dropdown is a convenience; typing the name still works
                log.exception("department list failed; the card will take a typed department")
                depts = []

            def inp(name: str, label: str, hint_: str) -> dict:
                el = {"tag": "input", "name": name, "required": True, "label": {"tag": "plain_text", "content": label},
                      "label_position": "top", "placeholder": {"tag": "plain_text", "content": hint_}, "max_length": 200}
                if keep.get(name):
                    el["default_value"] = str(keep[name])[:200]
                return el

            def opt_inp(name: str, label: str, hint_: str) -> dict:
                el = inp(name, label, hint_)
                el["required"] = False
                return el

            def dept_el(dropdown: bool) -> dict:
                if dropdown and depts:
                    el = {"tag": "select_static", "name": "dept", "required": False,
                          "placeholder": {"tag": "plain_text", "content": "部门（点开选大类，如 NE Team）· Department (pick a group, e.g. NE Team)"},
                          "options": [{"text": {"tag": "plain_text", "content": t}, "value": v} for t, v in depts]}
                    if keep.get("dept") in {v for _t, v in depts}:
                        el["initial_option"] = keep["dept"]
                    return el
                el = inp("dept", "部门 · Department", "DMS 里的部门名，如 NE Team · department name in DMS, e.g. NE Team")
                return el

            def build(dropdown: bool) -> dict:
                country = {"tag": "select_static", "name": "country", "required": True,
                           "placeholder": {"tag": "plain_text", "content": "国家编码 · Country code"},
                           "initial_option": keep.get("country") if keep.get("country") in {v for _t, v in self.create.COUNTRIES} else "US",
                           "options": [{"text": {"tag": "plain_text", "content": t}, "value": v} for t, v in self.create.COUNTRIES]}
                els = [inp("name", "姓名 · Name", "临时工的姓名，如 John Smith · the worker's name, e.g. John Smith"),
                       inp("phone", "手机 · Phone", "手机号，不限位数，如 7725550001 · any length, e.g. 7725550001"),
                       opt_inp("email", "邮箱（可不填）· Email (optional)", "填了就把初始密码发到这个邮箱 · if given, the initial password is mailed there"),
                       country,
                       dept_el(dropdown),
                       opt_inp("dept_text", "更具体的部门（可选）· A more specific department (optional)",
                               "要更具体就手写，如 JFK；不写就用上面选的 · type it if you need one deeper, e.g. JFK; empty = the pick above"),
                       inp("org", "组织 / 车队 · Organisation / fleet", "车队或站点的名字，如 TAL-AMG（不分大小写）· fleet or site name, e.g. TAL-AMG (case-insensitive)"),
                       inp("post", "岗位（可多个）· Post(s)", "写个大概就行，如 签到，签退 / DSP Sorter；多个用逗号隔开 · a rough name is fine; separate several with commas"),
                       {"tag": "button", "name": "submit", "action_type": "form_submit", "type": "primary",
                        "text": {"tag": "plain_text", "content": "提交 Submit"},
                        "value": {"act": "create_form", "requester": requester, "private": private, "qid": card_msg}}]
                note = ((hint + "\n") if hint else "") + "提交后机器人先核对，会弹确认卡，你确认后才会真正创建；创建后不能撤回。" \
                    + "\nThe bot checks first and shows a confirm card; nothing is created until you confirm, and it cannot be undone." \
                    + "\n也可以直接发指令（不带姓名，账号名 = 手机号）/ Or type: 创建 <组织/车队> <岗位> <部门> <手机号…> <邮箱>"
                if not dropdown and depts:
                    note += "\n（部门太多放不进卡片，请直接写部门名。Too many departments for the card: please type the department name.）"
                return self._create_card(els, note)
            card = build(True)
            dropdown = bool(depts) and len(json.dumps(card, ensure_ascii=False).encode()) <= self._CARD_TOTAL
            if not dropdown:
                card = build(False)
            log.info("create form: depts=%d dropdown=%s card_bytes=%d", len(depts), dropdown,
                     len(json.dumps(card, ensure_ascii=False).encode()))
            if not self.lark.send(chat_id, "interactive", card):
                self._safe_reply(card_msg, "卡片没能发出来（飞书拒绝了），可以直接发指令：创建 <组织/车队> <岗位> <部门> <手机号…> <邮箱>")
        except Exception:  # noqa: BLE001
            log.exception("create form failed")
            self._safe_reply(card_msg, "没能生成填写卡片，可以直接发指令：创建 <组织/车队> <岗位> <部门> <手机号…> <邮箱>")

    CREATE_KINDS = (("temp", "🧑‍🔧 临时工 · Temp worker"), ("emp", "🏢 内部员工（正式）· Internal employee"), ("ext", "🚚 外部员工（司机）· External driver"))

    def _send_create_hub(self, chat_id: str, card_msg: str, requester: str, private: bool) -> None:
        """创建账号: one place to start. A drop-down picks the type; the choice opens that type's own form."""
        info = ("**🧑‍🔧 临时工**　内部临时工账号\n　　需要：组织/车队、岗位、部门、手机号（可多个）、收密码的邮箱\n"
                "**🏢 内部员工（正式）**　公司正式员工\n　　需要：工号（姓名和邮箱从人事系统自动带出）、手机号、组织、岗位、部门\n"
                "**🚚 外部员工（司机）**　司机等外部人员\n　　需要：姓名、手机号、邮箱、车队，再点选岗位")
        card = {"config": {"wide_screen_mode": True},
                "header": {"title": {"tag": "plain_text", "content": "创建账号 · Create account"}, "template": "blue"},
                "elements": [
                    {"tag": "div", "text": {"tag": "lark_md", "content": "**要创建哪一类账号？** Which kind of account?"}},
                    {"tag": "hr"},
                    {"tag": "div", "text": {"tag": "lark_md", "content": info}},
                    {"tag": "hr"},
                    {"tag": "action", "actions": [{
                        "tag": "select_static", "placeholder": {"tag": "plain_text", "content": "▼ 点这里选类别 · Choose a type"},
                        "options": [{"text": {"tag": "plain_text", "content": label}, "value": k} for k, label in self.CREATE_KINDS],
                        "value": {"act": "create_kind", "requester": requester, "private": private, "qid": card_msg, "ts": int(time.time())}}]},
                    {"tag": "note", "elements": [{"tag": "plain_text", "content":
                     "选完会弹出对应的填写卡片；提交后机器人先核对，再弹确认卡，点确认才会真正创建，创建后不能撤回。\n"
                     "After you pick, a form opens; the bot checks it and shows a confirm card, nothing is created until you confirm (it cannot be undone)."}]}]}
        try:
            if not self.lark.send(chat_id, "interactive", card):
                self._safe_reply(card_msg, "卡片没能发出来（飞书拒绝了），可以直接发：新增临时工 / 创建内部员工 / 创建外部员工")
        except Exception:  # noqa: BLE001
            log.exception("create hub failed")
            self._safe_reply(card_msg, "没能生成选择卡片，可以直接发：新增临时工 / 创建内部员工 / 创建外部员工")

    def _on_create_kind(self, value: dict, option: str, clicker: str, chat_id: str, card_msg: str, toast) -> P2CardActionTriggerResponse:
        if clicker != value.get("requester"):
            return toast("error", "只有发起人本人可以选择。")
        fcfg = self._menu_fcfg("create")
        denied = self._access(fcfg, chat_id, clicker, "create")
        if denied or not fcfg.enabled or "create" not in self._features_on(clicker):
            return toast("error", denied or "该功能暂未开通，或你没有使用权限。")
        if option not in {k for k, _l in self.CREATE_KINDS}:
            return toast("error", "未知类别")
        issued = float(value.get("ts") or 0)
        if self.cfg.card_ttl_s > 0 and time.time() - issued > self.cfg.card_ttl_s:
            return toast("error", "这张卡片已过期，请重新发「创建账号」。")
        if not self.limiter.allow(clicker):
            return toast("error", "操作过于频繁，请稍后再试。")
        orig, private = str(value.get("qid") or card_msg), bool(value.get("private"))
        if option == "temp":
            self._submit(self._slow_pool, self._send_create_form, chat_id, orig, clicker, private)
        elif option == "emp":
            self._submit(self._pool, self._send_form, chat_id, orig, clicker, "create_emp", private)
        else:
            self._submit(self._pool, self._send_ext_form, chat_id, orig, clicker, private)
        return toast("info", "请在下面的卡片里填写。 Please fill in the card below.")

    def _on_create_step(self, act: str, value: dict, form: dict, clicker: str, chat_id: str, card_msg: str, toast) -> P2CardActionTriggerResponse:
        if clicker != value.get("requester"):
            return toast("error", "只有发起人本人可以提交。")
        fcfg = self._menu_fcfg("create")
        denied = self._access(fcfg, chat_id, clicker, _ACT_KEY.get("create", "create"))
        if denied or not fcfg.enabled or "create" not in self._features_on(clicker):
            return toast("error", denied or "该功能暂未开通，或你没有使用权限。")
        vals = {k: " ".join(str((form or {}).get(k) or "").split())[:300] for k in ("name", "phone", "email", "country", "dept", "dept_text", "org", "post")}
        if vals["dept_text"]:                                # a typed, more specific department wins over the drop-down's region
            vals["dept"] = vals["dept_text"]
        for k, label in (("name", "姓名"), ("phone", "手机"), ("dept", "部门（选一个，或在下面手写更具体的）"), ("org", "组织 / 车队"), ("post", "岗位")):
            if not vals[k]:
                return toast("error", f"请填写「{label}」。")
        if not self.limiter.allow(clicker):
            return toast("error", "操作过于频繁，请稍后再试。")
        self._submit(self._slow_pool, self._create_from_form, chat_id, card_msg, clicker, bool(value.get("private")), vals)
        return toast("info", "已提交，正在核对…")

    def _create_from_form(self, chat_id: str, card_msg: str, requester: str, private: bool, vals: dict) -> None:
        """Check the typed names against DMS. Something does not match: the same card comes back with the rest kept and
        the reason (and close names) in its note. All good: the normal command runs and the confirm card follows."""
        try:
            keep = dict(vals)
            dept_name = vals["dept"]
            if dept_name.isdigit():                          # the dropdown sends the department id; the command wants its name
                dept_name = next((n for did, n, _p in self.create.dms.dept_paths_cached() if str(did) == dept_name), "")
                if not dept_name:
                    return self._send_create_form(chat_id, card_msg, requester, private, keep={**keep, "dept": ""},
                                                  hint="这个部门已经不在 DMS 里了，请重新选一个。")
            ctx = Ctx(requester, chat_id, card_msg, private=private)
            out, plan = self.create.prepare_form(vals["name"], vals["phone"], vals["email"], vals["country"], dept_name,
                                                 vals["org"], vals["post"], ctx)
            if plan is None:
                if out.kind in (INVALID, NOTFOUND):
                    return self._send_create_form(chat_id, card_msg, requester, private, keep=keep,
                                                  hint="⚠️ " + out.text.strip()[:300] + "\n请改正有问题的那一项再提交，其他项已经帮你保留。")
                return self._deliver(out, ctx, None, what="创建临时工")
            self._send_card(ctx, create_card(plan, ctx, self.cfg.create.dry_run, uuid.uuid4().hex))
        except Exception:  # noqa: BLE001
            log.exception("create form check failed")
            self._safe_reply(card_msg, "核对时出错了，请稍后再试，或直接发指令创建。")

    # ---- 创建外部员工: a form for the four typed things; the post (that fleet's posts) and 多人派送 are picked on the confirm card
    def _send_ext_form(self, chat_id: str, card_msg: str, requester: str, private: bool,
                       keep: dict | None = None, hint: str = "") -> None:
        keep = keep or {}

        def inp(name: str, label: str, hint_: str) -> dict:
            el = {"tag": "input", "name": name, "required": True, "label": {"tag": "plain_text", "content": label},
                  "label_position": "top", "placeholder": {"tag": "plain_text", "content": hint_}, "max_length": 100}
            if keep.get(name):
                el["default_value"] = str(keep[name])[:100]
            return el
        els = [inp("name", "姓名 · Name", "司机的姓名，如 John Smith · the driver's name, e.g. John Smith"), inp("phone", "手机号 · Phone", "手机号 / 账号号码，不限位数，如 · any length, e.g. 7725550001"),
               inp("email", "邮箱（接收初始密码）· Email (receives the initial password)", "任意邮箱，如 · any mailbox, e.g. name@example.com"),
               inp("fleet", "车队 · Fleet", "车队名，如 LDJ-M88（写错了会列出相近的）· e.g. LDJ-M88 (close names are suggested if it is wrong)"),
               inp("post", "岗位 · Post", "如 Driver（写一部分也行，写错了会列出相近的）· e.g. Driver (part of the name is fine; close names are suggested)"),
               {"tag": "button", "name": "submit", "action_type": "form_submit", "type": "primary",
                "text": {"tag": "plain_text", "content": "提交 Submit"},
                "value": {"act": "ext_form", "requester": requester, "private": private, "qid": card_msg}}]
        note = ((hint + "\n") if hint else "") + "提交后机器人先核对，再弹确认卡；多人派送在确认卡上点选（岗位也可再改），你确认后才会真正创建，创建后不能撤回。\nThe bot checks first, then shows a confirm card where you pick the post and multi-delivery; nothing is created until you confirm, and it cannot be undone."
        card = {"config": {"wide_screen_mode": True},
                "header": {"title": {"tag": "plain_text", "content": "创建外部员工 · Create external staff"}, "template": "blue"},
                "elements": [{"tag": "form", "name": "f", "elements": els},
                             {"tag": "note", "elements": [{"tag": "plain_text", "content": note}]}]}
        try:
            if not self.lark.send(chat_id, "interactive", card):
                self._safe_reply(card_msg, "卡片没能发出来（飞书拒绝了），请稍后再发「创建外部员工」。")
        except Exception:  # noqa: BLE001
            log.exception("external create form failed")
            self._safe_reply(card_msg, "没能生成填写卡片，请稍后再发「创建外部员工」。")

    def _on_ext_step(self, value: dict, form: dict, clicker: str, chat_id: str, card_msg: str, toast) -> P2CardActionTriggerResponse:
        if clicker != value.get("requester"):
            return toast("error", "只有发起人本人可以提交。")
        fcfg = self._menu_fcfg("create_ext")
        denied = self._access(fcfg, chat_id, clicker, "create")
        if denied or not fcfg.enabled or "create_ext" not in self._features_on(clicker):
            return toast("error", denied or "该功能暂未开通，或你没有使用权限。")
        vals = {k: " ".join(str((form or {}).get(k) or "").split())[:200] for k in ("name", "phone", "email", "fleet", "post")}
        for k, label in (("name", "姓名"), ("phone", "手机号"), ("email", "邮箱"), ("fleet", "车队"), ("post", "岗位")):
            if not vals[k]:
                return toast("error", f"请填写「{label}」。")
        if not self.limiter.allow(clicker):
            return toast("error", "操作过于频繁，请稍后再试。")
        self._submit(self._slow_pool, self._ext_from_form, chat_id, card_msg, clicker, bool(value.get("private")), vals)
        return toast("info", "已提交，正在核对…")

    def _ext_from_form(self, chat_id: str, card_msg: str, requester: str, private: bool, vals: dict) -> None:
        """Check what was typed against DMS. A problem: the same form comes back with the rest kept and the reason (and close
        fleet names) in its note. All good: the confirm card follows, with the post and 多人派送 to pick."""
        try:
            ctx = Ctx(requester, chat_id, card_msg, private=private)
            out, plan = self.create_ext.prepare(vals["name"], vals["phone"], vals["email"], vals["fleet"], ctx, post_text=vals["post"])
            if plan is None:
                if out.kind in (INVALID, NOTFOUND):
                    return self._send_ext_form(chat_id, card_msg, requester, private, keep=vals,
                                               hint="⚠️ " + out.text.strip()[:300] + "\n请改正有问题的那一项再提交，其他项已经帮你保留。")
                return self._deliver(out, ctx, None, what="创建外部员工")
            self._send_card(ctx, create_ext_card(plan, ctx, self.cfg.create.dry_run, uuid.uuid4().hex, int(time.time())))
        except Exception:  # noqa: BLE001
            log.exception("external create form check failed")
            self._safe_reply(card_msg, "核对时出错了，请稍后再试。")

    def _forward_reset(self, ctx: Ctx, text: str, denied: str) -> None:
        """Someone who may not reset passwords asked anyway: tell the owner (DM) who/where/what, and tell the asker that
        it was handed over. Nothing is executed. Rate-limited per person so it cannot be used to spam the owner."""
        who = dict(feature=RESET, requester=ctx.requester, chat_id=ctx.chat_id, message_id=ctx.message_id)
        if not self.cfg.owner_open_id:
            return self.lark.reply(ctx.message_id, denied)
        r0 = route(text)
        if r0 and r0.feature == RESET and r0.phone and not r0.email and r0.kind_hint != INTERNAL:
            self.audit.log(event="need_email", detail="reset asked without a mailbox: not forwarded", **who)   # the asker can fix it at once
            return self.lark.reply(ctx.message_id, RESET_NEED_EMAIL)
        if not self.limiter.allow(ctx.requester):
            self.audit.log(event="rate_limited", **who)
            return self.lark.reply(ctx.message_id, "操作过于频繁，请稍后再试。")
        said = " ".join(re.sub(r"@_user_\d+", " ", text).split())[:300]
        now = time.time()
        with self._lock:                                    # the same person asking the same thing again: no second DM
            fwd = self.__dict__.setdefault("_fwd_seen", {})
            for k in [k for k, t in fwd.items() if now - t > 600]:
                del fwd[k]
            again = (ctx.requester, said) in fwd
            fwd.setdefault((ctx.requester, said), now)
        if again:
            return self.lark.reply(ctx.message_id, "这个请求刚刚已经转给管理员了，请耐心等对方联系你，不用重复发。")
        card, note = self._owner_reset_card(ctx, text, said)
        try:
            if card:                         # the owner only taps 确认 / 取消 in the DM; the asker is told when it is done
                sent = self.lark.send(self.cfg.owner_open_id, "interactive", card, id_type="open_id")
            else:
                sent = self.lark.dm_owner(f"🔑 有人请求重置密码（对方没有重置权限，机器人没有执行任何操作）\n"
                                   f"{self.lark.who(ctx.requester, ctx.chat_id)}\n原话：{said or '（只点了重置按钮，没写内容）'}\n"
                                   + (f"没能直接生成确认卡：{note}\n" if note else "")
                                   + "需要的话你直接在群里用自己的权限发重置指令，或联系对方。")
            if sent is False:                                      # Lark refused the DM: never tell the asker it was handed over
                raise RuntimeError("owner DM was not accepted by Lark")
        except Exception:  # noqa: BLE001 - the asker must still get an answer
            log.exception("could not forward the reset request to the owner")
            with self._lock:
                self.__dict__.get("_fwd_seen", {}).pop((ctx.requester, said), None)      # so that asking again tries again
            return self.lark.reply(ctx.message_id, denied + "（没能通知到管理员，请直接联系管理员。）")
        self.audit.log(event="forwarded", detail=f"reset request routed to owner: {said[:60]}", **who)
        self.lark.reply(ctx.message_id, "重置密码需要管理员操作。已经把你的请求转给管理员，对方看到会联系你，请稍等；"
                                        "急的话也可以直接找管理员。")

    def _owner_reset_card(self, ctx: Ctx, text: str, said: str) -> tuple[dict | None, str]:
        """Build the usual 重置密码 confirm card (or the pick-an-account card) for the OWNER, from what the asker wrote, with
        who asked / where / what they said on top. Its buttons carry `fwd` (so the owner may press them in the DM) and the
        asker's message (so the asker is told the result). (None, why) when no card can be made."""
        r = route(text)
        owner = self.cfg.owner_open_id
        if not (r and r.feature == RESET and (r.phone or r.job)):
            return None, "指令里没有手机号或工号"
        octx = Ctx(owner, ctx.chat_id, ctx.message_id, private=True)
        try:
            dry = bool(r.dry or self.cfg.reset.dry_run)
            if r.job and not r.phone:
                out, staff = self.reset.prepare_job(r.job, octx)
                card = confirm_card(staff, octx, validate_phone(staff.phone)[0] or "", "", dry) if out.kind == CONFIRM and staff else None
            else:
                if not r.email and r.kind_hint != INTERNAL:
                    return None, "对方没写接收新密码的邮箱（外部员工必须写）"
                if r.email:
                    bad = self.reset.check_target_email(r.email, r.phone, octx)
                    if bad:
                        return None, bad.text
                out, staff = self.reset.prepare(r.phone, r.kind_hint, octx)
                phone = validate_phone(r.phone)[0] or r.phone
                if out.kind == CONFIRM and staff:
                    card = confirm_card(staff, octx, phone, r.email, dry)
                elif out.kind == CHOOSE and staff:
                    card = choice_card(staff, octx, phone, r.email, dry, uuid.uuid4().hex, out.text)
                else:
                    card = None
            if not card:
                return None, out.text
        except Exception:  # noqa: BLE001 - never lose the request: the caller falls back to a plain note
            log.exception("could not build the reset card for the owner")
            return None, "查询 DMS 时出错"
        origin = {"chat": ctx.chat_id, "msg": ctx.message_id, "by": ctx.requester}
        for el in card.get("elements") or []:
            for btn in el.get("actions") or []:
                if isinstance(btn.get("value"), dict):
                    btn["value"].update(fwd=origin, qid=ctx.message_id)
        safe = re.sub(r"[\[\]()<>*_`#~|\\]", " ", said)          # the asker's words must not become markdown / links on the owner's card
        card["elements"].insert(0, {"tag": "div", "text": {"tag": "lark_md", "content":
            f"🔑 **有人请求重置密码**（对方没有重置权限）\n{self.lark.who(ctx.requester, ctx.chat_id)}\n"
            f"**原话**：{safe or '（只点了重置按钮，没写内容）'}\n你点「确认重置」才会执行，点「取消」就什么都不做。"}})
        return card, ""

    def _menu_features(self, open_id: str) -> set[str]:
        """What the menu lists: the reset button is shown to everybody (a click is routed to the owner)."""
        on = self._features_on(open_id)
        return on | {"reset"} if self.cfg.reset.enabled else on

    RECALL_MAX, RECALL_WINDOW_S = 10, 24 * 3600

    def _recall_messages(self, ctx: Ctx, count: int, exclude: frozenset = frozenset()) -> None:
        """撤回消息: delete messages THIS BOT sent in this chat (last 24 h, at most 10). Touches nothing in DMS.
        Owner / allowed people / IT may delete any of them; everyone else only the replies to their own messages."""
        who = dict(feature="recall_msg", requester=ctx.requester, chat_id=ctx.chat_id, message_id=ctx.message_id)
        if not self.limiter.allow(ctx.requester):
            self.audit.log(event="rate_limited", **who)
            return self.lark.reply(ctx.message_id, "操作过于频繁，请稍后再试。", track=False)
        admin = self._sender_allowed(ctx.requester) or self._it_member(ctx.requester)

        def mine(row: dict) -> bool:
            return admin or (bool(row["reply_to"]) and self.sentlog.asker(row["reply_to"]) == ctx.requester)

        since = time.time() - self.RECALL_WINDOW_S
        if ctx.parent_id:                                           # quoted: exactly that one
            row = self.sentlog.get(ctx.parent_id)
            if not row or row["chat_id"] != ctx.chat_id or row["ts"] < since:
                return self.lark.reply(ctx.message_id, "只能撤回本群里机器人 24 小时内发的消息。你引用的这条不是，或已太久远。", track=False)
            rows = [row] if mine(row) else []
        else:
            n = min(max(count or 1, 1), self.RECALL_MAX)
            rows = [r for r in self.sentlog.recent(ctx.chat_id, since, 100) if mine(r) and r["message_id"] not in exclude][:n]
        if not rows:
            self.audit.log(event="denied" if not admin else "none", detail="recall_msg: nothing to recall", **who)
            return self.lark.reply(ctx.message_id, "没有可以撤回的机器人消息（只能撤回 24 小时内、本群里机器人发的；"
                                                   "普通成员只能撤回回复自己的那几条）。", track=False)
        done = 0
        for r in rows:
            try:
                ok = self.lark.recall(r["message_id"])
            except Exception:  # noqa: BLE001
                log.exception("recall failed")
                ok = False
            if ok:
                done += 1
                self.sentlog.forget(r["message_id"])
        self.audit.log(event="ok" if done else "failed", detail=f"recalled {done}/{len(rows)} bot messages", **who)
        text = ((f"已撤回 {done} 条机器人消息。" if done == len(rows) else
                 f"撤回了 {done}/{len(rows)} 条，其余飞书不让撤（可能太久或已删除）。")
                + "\n（只删消息，没有改动 DMS 数据。）")
        if not ctx.private:                       # in a group the result goes to the person's DM, so it does not add a message there
            if self.lark.send(ctx.requester, "text", {"text": "你在群里发的「撤回消息」已处理：" + text}, id_type="open_id") is not False:
                return
        self.lark.reply(ctx.message_id, text, track=False)

    def _menu_fcfg(self, key: str):
        return {"query": self.cfg.query, "query_site": self.cfg.query, "fleet": self.cfg.fleet, "fleet_swap": self.cfg.fleet, "driver_first": self.cfg.fleet, "undo": self.cfg.fleet,
                "grant": self.cfg.grant, "grant_rm": self.cfg.grant, "reset": self.cfg.reset, "status": self.cfg.status,
                "change_phone": self.cfg.change_phone, "create": self.cfg.create, "create_ext": self.cfg.create, "create_emp": self.cfg.create, "create_hub": self.cfg.create,
                }[key]

    def _safe_reply(self, message_id: str, text: str) -> None:
        try:
            self.lark.reply(message_id, text)
        except Exception:  # noqa: BLE001
            log.exception("menu reply failed")

    _IT_TTL_S = 600

    def _it_member(self, open_id: str) -> bool:
        """IT team for 重置密码: listed in RESET_IT_OPEN_IDS or a member of a RESET_IT_CHAT_IDS group (read from Lark,
        cached 10 min). Fails closed: a Lark error means "not a member"."""
        c = self.cfg
        if open_id and open_id in c.reset_it_open_ids:
            return True
        if not (open_id and c.reset_it_chat_ids):
            return False
        now = time.time()
        with self._lock:
            hit = getattr(self, "_it_cache", None)
            if hit and now - hit[0] < self._IT_TTL_S:
                return open_id in hit[1]
        members: set[str] = set()
        ok = True
        for cid in c.reset_it_chat_ids:
            try:
                members |= self.lark.chat_member_ids(cid)
            except Exception:  # noqa: BLE001
                log.exception("could not read the members of IT group %s", cid)
                ok = False
        with self._lock:
            self._it_cache = (now if ok else now - self._IT_TTL_S + 30, members)     # a failure is retried after 30 s
        return open_id in members

    def _reset_person(self, open_id: str) -> bool:
        """A person named by employee number in RESET_ALLOWED_EMPLOYEE_NOS (looked up in Lark, cached 10 min). Such a
        person may use 重置密码 and nothing else. Fails closed: a Lark error means "no"."""
        nos = self.cfg.reset_allowed_employee_nos
        if not (open_id and nos):
            return False
        now = time.time()
        with self._lock:
            hit = getattr(self, "_reset_cache", {}).get(open_id)
            if hit and now < hit[0]:
                return hit[1]
        try:
            ok = (self.lark.employee_no(open_id) or "").upper() in nos
            ttl = self._IT_TTL_S
        except Exception:  # noqa: BLE001
            log.exception("could not look up the employee number of %s", open_id)
            ok, ttl = False, 30
        with self._lock:
            if not hasattr(self, "_reset_cache"):
                self._reset_cache = {}
            self._reset_cache[open_id] = (now + ttl, ok)
        return ok

    def _chat_open(self, chat_id: str) -> bool:
        """A group the bot is in, when AUTO_WHITELIST_GROUPS is on."""
        return self.cfg.auto_open_groups and self.chats.is_open(chat_id)

    def _is_owner_dm(self, chat_id: str) -> bool:
        """A card click carries only a chat id. After a restart the owner's private chat is not known yet (it is learned from
        a message), so a chat that is NOT one of the groups the bot is in is taken to be the owner's DM and remembered.
        Only used for the owner; a failed or empty group list proves nothing, so it answers no."""
        if chat_id in self._owner_dms:
            return True
        if chat_id in self._group_ids:
            return False
        try:
            groups = self.lark.group_chats()
        except Exception:  # noqa: BLE001
            log.exception("could not list the bot's groups")
            return False
        if not groups:
            return False
        self._group_ids |= set(groups)
        if chat_id in groups:
            return False
        self.chats.add_owner_dm(chat_id)
        self._owner_dms.add(chat_id)
        log.info("learned the owner's private chat by elimination")
        return True

    def _grant_admin(self, open_id: str) -> bool:
        """菜单权限 (加/减) is stricter than the rest of the bot: the owner, or someone named in GRANT_ALLOWED_OPEN_IDS. Being
        in BOT_ALLOWED_OPEN_IDS is not enough, and an empty GRANT_ALLOWED_OPEN_IDS means the owner only (fail-closed)."""
        if not open_id:
            return False
        if self.cfg.owner_open_id and open_id.lower() == self.cfg.owner_open_id.lower():
            return True
        return open_id in self.cfg.grant.allowed_open_ids or self._grant_member(open_id)

    def _grant_room(self, private: bool, requester: str) -> bool:
        """Where 加/减菜单权限 is offered / accepted: a private chat for anyone allowed, and ANY chat for a grant admin (the owner,
        GRANT_ALLOWED_OPEN_IDS, GRANT_ADMIN_CHAT_IDS members). Everybody else never sees it in a group."""
        return bool(private) or self._grant_admin(requester)

    CREATE_KEYS = frozenset({"create", "create_ext", "create_emp", "create_hub"})
    _DEPT_MAX = 90                          # drop-down: at most this many options
    CREATE_SUB = frozenset({"create", "create_ext", "create_emp"})

    def _create_admin(self, open_id: str) -> bool:
        """创建临时工账号 / 创建外部员工: the owner or someone in the IT group (RESET_IT_* or GRANT_ADMIN_CHAT_IDS). Being in
        BOT_ALLOWED_OPEN_IDS is not enough. Fails closed (a Lark error means "no")."""
        if not open_id:
            return False
        if self.cfg.owner_open_id and open_id.lower() == self.cfg.owner_open_id.lower():
            return True
        return self._it_member(open_id) or self._grant_member(open_id)

    def _grant_member(self, open_id: str) -> bool:
        """A member of a GRANT_ADMIN_CHAT_IDS group (read from Lark, cached 10 min). Fails closed: a Lark error means "no"."""
        ids = self.cfg.grant_admin_chat_ids
        if not (open_id and ids):
            return False
        now = time.time()
        with self._lock:
            hit = getattr(self, "_grant_cache", None)
            if hit and now < hit[0]:
                return open_id in hit[1]
        members: set[str] = set()
        ok = True
        for cid in ids:
            try:
                members |= self.lark.chat_member_ids(cid)
            except Exception:  # noqa: BLE001
                log.exception("could not read the members of grant-admin group %s", cid)
                ok = False
        with self._lock:
            self._grant_cache = (now + (self._IT_TTL_S if ok else 30), members)
        return open_id in members

    def _access(self, fcfg, chat_id: str, open_id: str, key: str = "") -> str | None:
        if key == "create":                                        # 创建账号: the owner / the IT group only, in any chat
            if not self._create_admin(open_id):
                return ADMIN_ONLY
            if not self._sender_allowed(open_id):
                return None
        if key in NEVER_OPEN:                                      # add / remove menu permissions: owner / GRANT_ALLOWED_OPEN_IDS / GRANT_ADMIN_CHAT_IDS only
            if not self._grant_admin(open_id):
                return ADMIN_ONLY
            if self._sender_allowed(open_id) or self._grant_member(open_id):   # GRANT_ALLOWED_CHAT_IDS is not needed: this is DM-only
                if fcfg.allowed_open_ids and open_id.lower() != self.cfg.owner_open_id.lower() \
                        and open_id not in fcfg.allowed_open_ids and not self._grant_member(open_id):
                    return "你没有使用该功能的权限。"
                return None                                        # (DM-only is enforced where commands arrive)
        if key == "reset" and not self._sender_allowed(open_id) and self._reset_person(open_id):
            return None                                            # RESET_ALLOWED_EMPLOYEE_NOS: 重置密码 only, anywhere
        if chat_id in self._owner_dms and open_id.lower() == self.cfg.owner_open_id.lower():
            if fcfg.allowed_open_ids and open_id not in fcfg.allowed_open_ids:     # the owner's private chat: no group whitelist needed
                return "你没有使用该功能的权限。"
            return None
        if (open_id.lower() == self.cfg.owner_open_id.lower() and self.cfg.owner_open_id and chat_id not in fcfg.allowed_chat_ids
                and not self._chat_open(chat_id) and self._is_owner_dm(chat_id)):
            if fcfg.allowed_open_ids and open_id not in fcfg.allowed_open_ids:
                return "你没有使用该功能的权限。"
            return None                                            # the owner's private chat, found by elimination (see _is_owner_dm)
        if self._sender_allowed(open_id):                          # the owner / BOT_ALLOWED_OPEN_IDS
            if self._chat_open(chat_id):                           # a group the bot was pulled into: whitelisted for them
                if fcfg.allowed_open_ids and open_id not in fcfg.allowed_open_ids:
                    return "你没有使用该功能的权限。"
                return None
            return check_access(fcfg, chat_id, open_id, self._allow_list(), self.cfg.trusted_any_chat)
        if self._chat_open(chat_id):                               # anyone else, in a group the bot is in
            if key in NEVER_OPEN:                                   # handing out menu permissions is never open to everyone
                return ADMIN_ONLY
            if key in IT_ONLY:                                      # 重置密码 / 在职状态: the IT group only
                return None if self._it_member(open_id) else ADMIN_ONLY
            return None if key in self.cfg.open_features else ADMIN_ONLY
        return check_access(fcfg, chat_id, open_id, self._allow_list(), self.cfg.trusted_any_chat)

    def _stale(self, data, age_s: float) -> None:
        """A message older than MAX_EVENT_AGE_S (Lark redelivers a backlog after a reconnect) is never executed.
        In a DM from someone allowed we say so once, instead of leaving them wondering; groups stay silent."""
        msg, sender = data.event.message, data.event.sender.sender_id.open_id
        log.info("dropping stale message msg=%s age_s=%d", msg.message_id, age_s)
        if msg.chat_type != "p2p" or not self._sender_allowed(sender):
            return
        with self._lock:
            if msg.message_id in self._seen:
                return
            self._seen.add(msg.message_id)
        mins = max(1, round(age_s / 60))
        self._pool.submit(self.lark.reply, msg.message_id,
                          f"这条消息是约 {mins} 分钟前发的，当时机器人不在线，为安全起见没有执行。请重新发送。")

    def _should_handle(self, data) -> bool:
        """Decide silently (never reply) whether this event is for us: fresh, and in a group only when the bot
        itself is @-mentioned by someone allowed to use the bot. DMs are always ours."""
        msg, sender = data.event.message, data.event.sender.sender_id.open_id
        if not self._sender_allowed(sender):
            # anyone else gets silence, except an @ to the bot inside a group the bot is in (checked below)
            if not (msg.chat_type != "p2p" and self._chat_open(msg.chat_id)) and not self._reset_person(sender) \
                    and not (self._it_member(sender) or self._grant_member(sender)):      # a member of the IT group may talk to the bot anywhere (what is theirs: 加/减菜单权限, 创建账号)
                log.info("ignoring message from a user who may not use the bot chat_type=%s msg=%s",
                         msg.chat_type, msg.message_id)
                return False
        if msg.chat_type == "p2p":
            return True
        me = self.lark.bot_open_id()
        if not me:                                   # cannot tell who is addressed: say nothing rather than guess
            log.warning("bot open_id unknown, ignoring group message msg=%s", msg.message_id)
            return False
        ids = [getattr(getattr(m, "id", None), "open_id", None) for m in (msg.mentions or [])]
        if me not in ids:
            if self._auto_candidate(msg, sender, ids):
                return True                          # AUTO_DETECT_*: a clear command in a listed group needs no @
            log.info("group message not addressed to the bot: msg=%s mentions=%s me=%s", msg.message_id, ids, me)
            return False                             # @ someone else, or nobody
        return True

    def _auto_candidate(self, msg, sender: str, ids: list) -> bool:
        """No @: only a listed group, only a listed user (BOT_ALLOWED_OPEN_IDS / the owner), nobody @-ed, and the text is an
        unmistakable command of an enabled auto-detect feature (see `_auto_ok`)."""
        c = self.cfg
        if not c.auto_detect_features or msg.chat_id not in c.auto_detect_chat_ids or not self._sender_allowed(sender):
            return False
        if [i for i in ids if i]:                    # @ someone else: it is talking to a person, not to us
            return False
        try:
            text = json.loads(msg.content).get("text", "")
        except Exception:  # noqa: BLE001
            return False
        r = route(text)
        return bool(r) and self._auto_ok(r, text)

    def _auto_ok(self, r: Route, text: str) -> bool:
        """Is this route one of the auto-detect features, and specific enough (a person AND what to do) that it cannot be chatter?"""
        on = set(self.cfg.auto_detect_features)
        who = bool(r.phone or r.job or r.phones or r.batch)
        if r.feature == FLEET_SWAP:
            return "swap" in on and who and bool(r.words)
        if r.feature in (FLEET, FLEET_REMOVE):
            return "fleet" in on and who and bool(r.words)
        if r.feature == FLEET_BATCH:
            return "fleet" in on and bool(r.batch)
        if r.feature == QUERY:
            letters = re.sub(r"[\d\s+\-().,，、;；]", "", strip_mentions(text))       # a bare number is chatter, not a question
            return "query" in on and not r.name and bool(r.phone or r.job) and bool(letters)
        return False

    @staticmethod
    def _log_incoming(data, with_text: bool = False) -> None:
        """Log every inbound message's metadata (any type, any chat); the text only when it is a message the bot
        will act on (phone numbers masked). Never raises."""
        try:
            msg, sender = data.event.message, data.event.sender.sender_id.open_id
            text = "<not logged>"
            if with_text and msg.message_type == "text":
                text = re.sub(r"\d{7,}", lambda m: mask_phone(m.group(0)), json.loads(msg.content).get("text", ""))
            lag_ms = int(time.time() * 1000) - int(msg.create_time) if getattr(msg, "create_time", None) else -1
            log.info("incoming message: type=%s chat_type=%s sender=%s chat=%s msg=%s lag_ms=%s text=%r",
                     msg.message_type, msg.chat_type, sender, msg.chat_id, msg.message_id, lag_ms, text)
        except Exception:  # noqa: BLE001
            log.exception("failed to log incoming message")

    @staticmethod
    def _unknown_query_arg(text: str) -> bool:
        """A query that carries something we could not read (not a bare 查, not a masked number)."""
        rest = re.sub(r"@_user_\d+|[查搜看]|\b(?:find|check|query|search)\b|\s", "", text, flags=re.I)
        return bool(rest) and "*" not in rest

    @staticmethod
    def _batch_size(r: Route, text: str, ctx: Ctx) -> tuple[int, bool]:
        """(how many people a message names, whether its answer is built in another thread) for the commands that take a while:
        0 = quick, nothing to announce. -1 = a batch of unknown size (批量离职 by filters)."""
        if r.feature == GRANT:
            return len(r.phones) + len(ctx.mentions) + len(re.findall(r"@(?!_user_\d)\S", text)) or 1, False
        if r.feature == BULK_RESIGN:
            return -1, False
        if r.feature in (STATUS, MULTI) and len(r.targets) > 1:
            return len(r.targets), False
        if r.feature == FLEET_BATCH:
            return len(r.batch), False
        if r.feature == FLEET_SWAP and len(r.phones) > 1:
            return len(r.phones), True                         # its confirm card is built in the slow pool
        if r.feature in (FLEET, FLEET_REMOVE, FLEET_MULTI, DRIVER_FIRST) and len(r.phones) > 1:
            return len(r.phones), False
        if r.feature in (CREATE, CREATE_EMP):                  # several lookups (organisation, post, department, HR record)
            return max(len(r.phones), 1), False
        if r.feature == RESET:                                 # looks the person up, then mails a password
            return 1, False
        return 0, False

    def _working(self, ctx: Ctx, people: int = 0, defer: bool = False) -> None:
        """Answer at once: the emoji on the message and a small 「正在处理」 card. The slow part (DMS / Lark lookups) goes on behind it;
        the card is removed when the real answer is out (see _handle; `defer`: by whoever finishes the job in another thread, see
        _clear_working). Event-driven: nothing waits or polls for it."""
        try:
            self.lark.react(ctx.message_id, self.cfg.ack_emoji)
            who = f"（{people} 个人）" if people > 0 else ""
            card = {"config": {"wide_screen_mode": True},
                    "header": {"title": {"tag": "plain_text", "content": "⏳ 收到，正在处理"}, "template": "grey"},
                    "elements": [{"tag": "div", "text": {"tag": "lark_md", "content":
                                  f"正在查人、核对{who}，一般几秒钟；人多会慢一点，**请不要重复发**。\n"
                                  "查完会弹确认卡，**你点确认后才会真正修改**，现在什么都还没改。"}}]}
            mid = self.lark.send_card_id(ctx.chat_id, card)
            if mid:
                if defer:
                    self.__dict__.setdefault("_deferred_working", {})[ctx.message_id] = mid
                else:
                    _WORKING.get().append(mid)
        except Exception:  # noqa: BLE001 - a courtesy, never a reason to fail the command
            log.exception("could not send the working card")

    def _clear_working(self, ctx: Ctx) -> None:
        mid = self.__dict__.get("_deferred_working", {}).pop(ctx.message_id, None)
        if mid:
            try:
                self.lark.recall(mid)
            except Exception:  # noqa: BLE001
                log.exception("could not remove the working card")

    MAX_MENTIONS = 30

    def _mentions_to_jobs(self, ctx: Ctx, text: str) -> tuple[str | None, str]:
        """Each @-mentioned person's Lark 工号 (employee_no) replaces his @ in the command text, so the normal grant path looks him
        up in DMS by employee number. Returns (new text, note about the people skipped); (None, reason) when nobody could be used."""
        if len(ctx.mentions) > self.MAX_MENTIONS:
            return None, f"一次最多 @ {self.MAX_MENTIONS} 个人，你 @ 了 {len(ctx.mentions)} 个，请分批发。"
        got: list[str] = []
        skipped: list[str] = []

        def lookup(item):
            key, open_id = item
            try:
                emp = (self.lark.employee_no(open_id) or "").strip()
            except Exception:  # noqa: BLE001 - one failed lookup must not stop the others
                log.exception("lark employee_no lookup failed")
                emp = ""
            name = ""
            if not (emp and re.fullmatch(r"[A-Za-z]{0,3}\d{4,9}", emp)):
                try:
                    name = self.lark.user_name(open_id)
                except Exception:  # noqa: BLE001
                    name = ""
            return key, emp, name
        with ThreadPoolExecutor(max_workers=8) as ex:                 # one Lark call per person: all at once, not one after another
            looked = list(ex.map(lookup, ctx.mentions))
        for key, emp, name in looked:
            if emp and re.fullmatch(r"[A-Za-z]{0,3}\d{4,9}", emp):
                text = text.replace(key, f" {emp.upper()} ")
                got.append(emp.upper())
            else:
                skipped.append(name or key)
                text = text.replace(key, " ")
        self.audit.log(feature=GRANT, event="mentions_resolved", requester=ctx.requester, chat_id=ctx.chat_id,
                       message_id=ctx.message_id, detail=f"mentions={len(ctx.mentions)} resolved={len(got)} skipped={len(skipped)}")
        note = ("这几位没取到工号，已跳过：" + "、".join(skipped) + "（Lark 里没填工号，或机器人没有读取通讯录工号的权限）。") if skipped else ""
        if not got:
            return None, note or "没有取到任何人的工号。"
        return text, note

    def _handle(self, ctx: Ctx, text: str) -> None:
        t0 = time.monotonic()
        tok = SILENT.set(ctx.auto)
        wtok = _WORKING.set([])
        try:
            self._handle_inner(ctx, text)
        finally:
            for mid in _WORKING.get():                  # the 「正在处理」 card has done its job: the real answer is out (or failed)
                try:
                    self.lark.recall(mid)
                except Exception:  # noqa: BLE001
                    log.exception("could not remove the working card")
            _WORKING.reset(wtok)
            SILENT.reset(tok)
            PIN.set(None)                                       # a pinned person (by 员工ID) is only for this one message
            log.info("handled msg=%s in %d ms", ctx.message_id, (time.monotonic() - t0) * 1000)

    def _handle_inner(self, ctx: Ctx, text: str) -> None:
        _CUR_TEXT.set(text)
        _CUR_WHO.set((ctx.requester, ctx.chat_id))
        try:
            r = route(text)
            if not r and off_topic(strip_mentions(text)):      # a question about a task / waybill / delivery party: not ours, say nothing
                log.info("off-topic message ignored (tasks / waybills): msg=%s", ctx.message_id)
                return
            if not r or r.feature == MENU_CMD:                  # "菜单" / a bare @ / anything not a command -> the feature menu card
                return self._send_card(ctx, self._menu_card(ctx))
            if r.feature == HELP_CMD:
                return self.lark.reply(ctx.message_id, self._help(ctx.requester, ctx.private))
            if r.feature == RECALL_MSG:
                return self._recall_messages(ctx, r.count)
            n_batch, defer = self._batch_size(r, text, ctx)
            if n_batch and not ctx.auto:
                fc = self._fcfg(r.feature)
                if fc.enabled and not self._access(fc, ctx.chat_id, ctx.requester, _KEY.get(r.feature, "")) and \
                        (r.feature != GRANT or self._grant_room(ctx.private, ctx.requester)):     # only for somebody who is allowed anyway
                    self._working(ctx, max(n_batch, 0), defer)
            r = self._reroute(r, ctx)
            if ctx.auto and not self._auto_ok(r, text):         # no @: only exactly what was enabled (a 加权限 that turned out to be menus is not)
                log.info("auto-detect: %s is not enabled for no-@ messages, ignored", r.feature)
                return
            fcfg = self._fcfg(r.feature)
            if not fcfg.enabled:
                return self.lark.reply(ctx.message_id, "该功能暂未开通。")
            denied = self._access(fcfg, ctx.chat_id, ctx.requester, _KEY.get(r.feature, ""))
            if denied:
                self.audit.log(feature=r.feature, event="denied", requester=ctx.requester,
                               chat_id=ctx.chat_id, message_id=ctx.message_id, detail=denied)
                if r.feature == RESET:                          # not theirs to run, but never a dead end: route it to the owner
                    return self._forward_reset(ctx, text, denied)
                return self.lark.reply(ctx.message_id, denied)
            if r.feature == GRANT and not self._grant_room(ctx.private, ctx.requester):     # 加 / 减菜单权限: a private chat, or anywhere for a grant admin
                self.audit.log(feature=r.feature, event="denied", requester=ctx.requester, chat_id=ctx.chat_id,
                               message_id=ctx.message_id, detail="grant in a group")
                return self.lark.reply(ctx.message_id, "加 / 减菜单权限只能由管理员使用，或在私聊里做，请私聊我。 "
                                                       "Menu assign (add / remove) is for admins, or in a private chat with the bot.")
            if r.feature == GRANT and (ctx.mentions or re.search(r"@(?!_user_\d)\S", text)):
                # "加权限 @张三 @李四 司机画像": real @-mentions become their Lark employee number; an @ that arrives as plain text
                # (a relay) is looked up by NAME in Lark (by company email). Either way the numbers go through the normal grant path.
                notes: list[str] = []
                if ctx.mentions:
                    text, left = self._mentions_to_jobs(ctx, text)
                    if left:
                        notes.append(left)
                if text is not None and re.search(r"@(?!_user_\d)\S", text):
                    try:
                        text, _found, problems = resolve_at_names(text, self.lark.find_users)
                    except Exception:  # noqa: BLE001
                        log.exception("name lookup in Lark failed")
                        problems = ["没能向 Lark 查人，请直接写工号或手机号。"]
                    notes += problems
                if text is None or not re.search(r"(?i)\bgl\d{4,9}\b|\b\d{4,}\b", text):
                    return self.lark.reply(ctx.message_id, "\n".join(notes) or "没有取到任何人的工号。")
                if notes:
                    self.lark.reply(ctx.message_id, "这几位没处理，已跳过：\n" + "\n".join(f"· {n}" for n in notes))
                _CUR_TEXT.set(text)
                r = self._reroute(route(text) or r, ctx)
            if r.feature == GRANT and r.words:                  # "加权限 张三 李四 司机画像": a typed name that is no menu becomes his employee number
                try:
                    found, problems = self.grant.names_to_jobs(r.words)
                except DmsAuthError:
                    raise
                except Exception:  # noqa: BLE001 - a failed name lookup must not block numbers that were typed
                    log.exception("name lookup for a grant failed")
                    found, problems = [], []
                if problems:
                    return self.lark.reply(ctx.message_id, "\n".join(problems))
                if found:
                    for typed, job in found:
                        text = re.sub(re.escape(typed).replace(r"\ ", r"\s+"), f" {job} ", text, count=1, flags=re.I)
                    _CUR_TEXT.set(text)
                    r = self._reroute(route(text) or r, ctx)
            if r.feature == CREATE_EXT:                         # the card is the only way in: name / phone / mailbox / fleet typed, post picked
                self.lark.react(ctx.message_id, self.cfg.ack_emoji)
                return self._send_ext_form(ctx.chat_id, ctx.message_id, ctx.requester, ctx.private)
            if r.feature == CHANGE_PHONE and (not (r.phone and r.new_phone) or r.phone == r.new_phone):
                return self.lark.reply(ctx.message_id, "改手机号需要同时写出旧号和新号两个不同的手机号，"
                                                       "如：改手机号 <旧号> <新号>。")
            key = _BARE_FORM.get((r.feature, bool(r.remove))) or _BARE_FORM.get((r.feature, False))
            bare = re.sub(r"@_user_\d+|\s", "", text)
            if key and (self._grant_room(ctx.private, ctx.requester) or not key.startswith("grant")) and len(bare) <= 12 and not re.search(r"[\d*]", bare) and not (
                    r.phone or r.job or r.name or r.phones or r.words or r.email or r.targets or r.rest or r.site):
                self.lark.react(ctx.message_id, self.cfg.ack_emoji)               # just the command word, nothing else: open its form card
                if key == "create" and "临时" not in bare:                  # 创建账号 / 开户: which kind? 新增临时工 is clear
                    self._send_create_hub(ctx.chat_id, ctx.message_id, ctx.requester, ctx.private)
                elif key == "create":
                    self._submit(self._slow_pool, self._send_create_form, ctx.chat_id, ctx.message_id, ctx.requester, ctx.private)
                else:
                    self._send_form(ctx.chat_id, ctx.message_id, ctx.requester, key, ctx.private)
                return
            pinned = None
            if r.feature in (FLEET, FLEET_REMOVE, FLEET_MULTI, FLEET_SWAP, DRIVER_FIRST, STATUS) and r.job and not r.phone and not r.phones:
                try:                                          # "add 502423 AUS02-DOM driver": the employee number names the driver
                    pinned, phone, miss = self.fleet.staff_for_job(r.job, ctx, any_status=(r.feature == STATUS),
                                                                   scope=r.scope)
                except Exception as e:  # noqa: BLE001
                    log.exception("employee-number lookup failed")
                    return self._deliver(Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", str(e)), ctx, r)
                if isinstance(miss, InternalOnly) and miss.staff is not None and r.feature in (FLEET, FLEET_REMOVE):
                    return self._internal_post(ctx, r, miss)
                if miss:
                    return self._deliver(miss, ctx, r)
                if r.feature != STATUS:
                    PIN.set(pinned)                           # add / remove / swap: use exactly this account, not whoever the phone finds
                r = dataclasses.replace(r, phone=phone, phones=(phone,), job="")
            if r.feature not in (GRANT, CHANGE_PHONE_CONFIRM, UNDO, QUERY_ORG, QUERY_SITE, BULK_RESIGN) and not r.phone and not r.job and not r.phones and not r.name and not r.batch:   # 查车队 has no number at all
                fkey = _BARE_FORM.get((r.feature, bool(r.remove))) or _BARE_FORM.get((r.feature, False))
                if fkey and r.feature != QUERY and (self._grant_room(ctx.private, ctx.requester) or not fkey.startswith("grant")):
                    self.lark.react(ctx.message_id, self.cfg.ack_emoji)           # the feature is clear but the details are not: its form card, not an error
                    if fkey == "create":
                        self._submit(self._slow_pool, self._send_create_form, ctx.chat_id, ctx.message_id, ctx.requester, ctx.private)
                    else:
                        self._send_form(ctx.chat_id, ctx.message_id, ctx.requester, fkey, ctx.private)
                    return
                self.alerts.note(INVALID, r.feature, "没有识别到手机号", _CUR_TEXT.get(), _CUR_WHO.get())
                return self.lark.reply(ctx.message_id, "没有识别到手机号，请把号码发完整。" + (
                    "\n查询支持这几种写法：\n· 手机号：查 8132032728 或 谁8132032728\n· 工号：查 GL700509 或 查 700001"
                    "\n· 车队：查车队 站点-车队名（如 查车队 ABC-XYZ）" if r.feature == QUERY and self._unknown_query_arg(text) else ""))
            if not self.limiter.allow(ctx.requester):
                self.audit.log(feature=r.feature, event="rate_limited", requester=ctx.requester,
                               chat_id=ctx.chat_id, message_id=ctx.message_id)
                return self.lark.reply(ctx.message_id, "操作过于频繁，请稍后再试。")

            if r.feature == BULK_RESIGN:
                if not self._create_admin(ctx.requester):                    # many people at once: the owner / IT group / admins only
                    return self.lark.reply(ctx.message_id, ADMIN_ONLY)
                if not (r.site and r.rest and r.words):                      # a filter is missing: the form, not an error line
                    self.lark.react(ctx.message_id, self.cfg.ack_emoji)
                    return self._send_form(ctx.chat_id, ctx.message_id, ctx.requester, "status", ctx.private)
                self._submit(self._slow_pool, self._prepare_bulk_resign, ctx, r)        # reads every worker's detail: not on the 3-second path
                return
            if r.feature == CREATE_EMP:
                out, plan = self.create_emp.prepare(r.job, r.phones, r.words, ctx, r.dry)
                if out.kind == CONFIRM and plan:
                    self._send_card(ctx, create_emp_card(plan, ctx, r.dry or self.cfg.create.dry_run, uuid.uuid4().hex))
                else:
                    self._deliver(out, ctx, r, what="创建内部员工")
                return
            if r.feature == CREATE:
                out, plan = self.create.prepare(r.phones, r.words, r.email, ctx, r.dry)
                if out.kind == CONFIRM and plan:
                    self._send_card(ctx, create_card(plan, ctx, r.dry or self.cfg.create.dry_run, uuid.uuid4().hex))
                else:
                    self._deliver(out, ctx, r, what="创建账号")
                return
            if r.feature == RESET:                # every use of 重置密码 is on record: who, when, where (app.oplog)
                self.audit.log(feature="reset_pwd", event="requested", requester=ctx.requester, chat_id=ctx.chat_id,
                               message_id=ctx.message_id, detail=f"kind={r.kind_hint or '-'} dry={bool(r.dry)}")
            if r.feature == UNDO and not r.phone and self._undo_menu_grant(ctx, r):
                return
            if r.feature == UNDO:
                out, card = self.undo.prepare(r.phone, ctx, self._sender_allowed(ctx.requester) or self._it_member(ctx.requester))
                if card:
                    self._send_card(ctx, card)
                else:
                    self._deliver(out, ctx, r, what="撤回")
                return
            if r.feature == QUERY_SITE:
                self.lark.react(ctx.message_id)
                self.audit.log(feature=r.feature, event="ok", requester=ctx.requester, chat_id=ctx.chat_id,
                               message_id=ctx.message_id, detail=" ".join(r.words)[:80])
                return self.lark.reply(ctx.message_id, self.fleet.site_fleets(r.words))
            if r.feature == QUERY_ORG:
                self.lark.react(ctx.message_id)
                self.audit.log(feature=r.feature, event="ok", requester=ctx.requester, chat_id=ctx.chat_id,
                               message_id=ctx.message_id, detail=" ".join(r.words)[:80])
                return self.lark.reply(ctx.message_id, self.fleet.org_exists(r.words))
            if r.feature == QUERY and len(r.targets) > 1:
                return self._query_many(r, ctx)
            if r.feature == QUERY:
                full = self._query_full(ctx.requester)
                out, card = (self.query.run_name(r.name, ctx, full=full) if r.name else
                             self.query.run_dsp(r.phone, ctx, r.job, full=full) if r.dsp else self.query.run(r.phone, ctx, r.job, full=full))
                if card:
                    self._send_card(ctx, card)
                else:
                    self._deliver(out, ctx, r, what="查询")
                return
            if r.feature == STATUS and len(r.targets) > 1:
                return self._status_batch(ctx, r)
            if r.feature == FLEET_BATCH:
                out, plan = self.fleet.prepare_batch(r.batch, ctx, r.dry, allow_internal=self._grant_admin(ctx.requester))
                if out.kind == CONFIRM and plan:
                    self._send_card(ctx, fleet_batch_card(plan, ctx, r.dry or self.cfg.fleet.dry_run, uuid.uuid4().hex))
                else:
                    self._deliver(out, ctx, r, what="批量添加/移除岗位")
                return
            if r.feature in (FLEET, FLEET_REMOVE) and len(r.phones) > 1 and r.words and not r.scope:
                # several numbers, one organisation + post: the same change for each, one confirm card
                op = "remove" if r.feature == FLEET_REMOVE else "add"
                r = dataclasses.replace(r, feature=FLEET_BATCH, batch=tuple((op, p, r.words) for p in r.phones))
                out, plan = self.fleet.prepare_batch(r.batch, ctx, r.dry, allow_internal=self._grant_admin(ctx.requester))
                if out.kind == CONFIRM and plan:
                    self._send_card(ctx, fleet_batch_card(plan, ctx, r.dry or self.cfg.fleet.dry_run, uuid.uuid4().hex))
                else:
                    self._deliver(out, ctx, r, what="批量添加/移除岗位")
                return
            if r.feature == FLEET_SWAP and len(r.phones) > 1:                # "转BNA-ROL 号码1 号码2 …": the same new fleet for each
                self._submit(self._slow_pool, self._prepare_swap_batch, ctx, r)        # one lookup per person: not on the 3-second path
                return
            if r.feature in (FLEET, FLEET_REMOVE, FLEET_MULTI, FLEET_SWAP, DRIVER_FIRST) and len(r.phones) > 1:
                return self.lark.reply(ctx.message_id, "一次只能给一个手机号操作。")
            if r.feature == FLEET_MULTI:
                out, plan = self.fleet.prepare_multi(r.phone, r.words, r.ops, ctx, r.dry)
                if out.kind == CONFIRM and plan:
                    self._send_card(ctx,
                                   fleet_multi_card(plan, ctx, r.dry or self.cfg.fleet.dry_run, uuid.uuid4().hex))
                else:
                    self._deliver(out, ctx, r, what="修改岗位")
            elif r.feature == DRIVER_FIRST:
                out, plan = self.driver_first.prepare(r.phone, r.words, ctx, r.dry)
                if isinstance(out, InternalOnly):
                    out = Outcome(INVALID, "Driver 置顶只适用于外部员工（司机）。")
                if out.kind == CONFIRM and plan:
                    self._send_card(ctx, driver_first_card(plan, ctx, r.dry or self.cfg.fleet.dry_run, uuid.uuid4().hex))
                else:
                    self._deliver(out, ctx, r, what="Driver 置顶")
            elif r.feature == FLEET_SWAP:
                out, plan = self.fleet.prepare_swap(r.phone, r.words, ctx, r.dry)
                if out.kind == CONFIRM and plan:
                    self._send_card(ctx, fleet_card(plan, ctx, r.dry or self.cfg.fleet.dry_run, uuid.uuid4().hex))
                else:
                    self._deliver(out, ctx, r, what="换车队")
            elif r.feature in (FLEET, FLEET_REMOVE):
                out, plan = self.fleet.prepare(r.phone, r.words, ctx, r.dry, remove=r.feature == FLEET_REMOVE)
                if isinstance(out, InternalOnly) and out.staff is not None:       # not a driver: an internal employee
                    return self._internal_post(ctx, r, out)
                if out.kind == CONFIRM and plan:
                    self._send_card(ctx, (fleet_batch_card if isinstance(plan, BatchPlan) else fleet_multi_card if isinstance(plan, MultiPlan) else fleet_card)(
                        plan, ctx, r.dry or self.cfg.fleet.dry_run, uuid.uuid4().hex))
                else:
                    self._deliver(out, ctx, r, what="移除岗位" if r.feature == FLEET_REMOVE else "添加组织/岗位")
            elif r.feature == GRANT:
                out, plan = self.grant.prepare_words(r.words, ctx, r.dry, r.phones, remove=r.remove)
                loose = out.text.startswith("整棵菜单树里没有叫")          # nothing spelled like that: the words may be several menus
                if (r.phones and not (out.kind == CONFIRM and plan) and (loose or not getattr(out, "options", ()))
                        and out.kind in (NOTFOUND, INVALID) and len([w for w in r.words if w not in self.grant._MENU_FILLER]) >= 2):
                    mout, mplans = self.grant.prepare_menus(r.words, r.phones, ctx, r.dry, remove=r.remove)   # "<号码> 菜单A 菜单B 菜单C"
                    if mout.kind == CONFIRM and mplans:
                        return self._send_card(ctx, grant_card_multi(mplans, ctx, r.dry or self.cfg.grant.dry_run, uuid.uuid4().hex, r.phones, r.remove))
                    if not loose and (mout.kind in (NOTFOUND, ESCALATE) or mout.text != out.text and "最多" in mout.text):
                        out = mout
                if out.kind == CONFIRM and plan:
                    card = grant_card(plan, ctx, r.dry or self.cfg.grant.dry_run, uuid.uuid4().hex, r.phones, r.remove)
                    self._send_card(ctx, card)
                elif getattr(out, "options", ()) and out.kind == INVALID:      # several menus fit: let the person tap one
                    self._send_card(ctx, grant_choice_card(out, ctx, r.dry or self.cfg.grant.dry_run, uuid.uuid4().hex,
                                                           r.phones, asked=" ".join(r.words)))
                else:
                    if not ctx.private:                       # the usage line of 加权限 is shown in a private chat / the admin group only
                        out = dataclasses.replace(out, text=out.text.replace(grant_usage, "").replace(grant_rm_usage, "").strip()
                                                  or self._help(ctx.requester, False))
                    self._deliver(out, ctx, r, what="减菜单权限" if r.remove else "加菜单权限")
            elif r.feature == MULTI and len(r.targets) > 1:
                out, plan = self.multi.prepare_batch(r.targets, r.status, ctx, r.dry)
                if out.kind == CONFIRM and plan:
                    self._send_card(ctx, multi_batch_card(plan, ctx, r.dry or self.cfg.fleet.dry_run, uuid.uuid4().hex))
                else:
                    self._deliver(out, ctx, r)
            elif r.feature == MULTI:
                if len(r.phones) > 1:
                    self._deliver(Outcome(INVALID, "多人派送一次只能改一个号码，请分开发。"), ctx, r)
                else:
                    out, plan = self.multi.prepare(r.phone or "", r.status, ctx, r.dry, job=r.job)
                    if out.kind == CONFIRM and plan:
                        self._send_card(ctx, multi_card(plan, ctx, r.dry or self.cfg.fleet.dry_run, uuid.uuid4().hex))
                    else:
                        self._deliver(out, ctx, r)
            elif r.feature == STATUS:
                out, plan = self.status.prepare(r.phone, r.status, ctx, r.dry, log_prepared=True,
                                                staff=pinned if r.feature == STATUS else None)
                if out.kind == CONFIRM and plan:
                    self._send_card(ctx,
                                   status_card(plan, ctx, r.dry or self.cfg.status.dry_run, uuid.uuid4().hex))
                else:
                    self._deliver(out, ctx, r)
            elif r.feature == CHANGE_PHONE:
                out, card, plan = self.change_phone.prepare(r.phone, r.new_phone, ctx)
                if card:
                    self._send_card(ctx, card)
                elif out.kind == CONFIRM and plan:               # nothing is sent to the new number until the requester confirms
                    self._send_card(ctx, change_phone_card(plan, ctx, uuid.uuid4().hex))
                else:
                    self._deliver(out, ctx, r, what="改手机号")
            elif r.feature == CHANGE_PHONE_CONFIRM:
                out = self.change_phone.confirm(r.captcha, ctx)
                self._deliver(out, ctx, r, what="改手机号")
            elif r.feature == RESET and r.job:
                out, staff = self.reset.prepare_job(r.job, ctx)
                if out.kind == CONFIRM and staff:
                    self._send_card(ctx,
                                   confirm_card(staff, ctx, validate_phone(staff.phone)[0] or "", "", r.dry))
                else:
                    self._deliver(out, ctx, r)
            else:
                if not r.email and r.kind_hint != INTERNAL:     # the mailbox must be typed: never fall back to the requester's
                    return self._deliver(Outcome(INVALID, RESET_NEED_EMAIL), ctx, r)
                if r.email:
                    bad = self.reset.check_target_email(r.email, r.phone, ctx)
                    if bad:
                        return self._deliver(bad, ctx, r)
                out, staff = self.reset.prepare(r.phone, r.kind_hint, ctx)
                if out.kind == CONFIRM and staff:
                    phone = validate_phone(r.phone)[0] or r.phone
                    self._send_card(ctx, confirm_card(staff, ctx, phone, r.email, r.dry))
                elif out.kind == CHOOSE and staff:
                    phone = validate_phone(r.phone)[0] or r.phone
                    self._send_card(ctx, choice_card(staff, ctx, phone, r.email, r.dry or self.cfg.reset.dry_run,
                                                     uuid.uuid4().hex, out.text))
                else:
                    self._deliver(out, ctx, r)
        except Exception as e:  # noqa: BLE001
            log.exception("unhandled error in handler")
            where = ""
            try:                                           # the innermost frame inside this project: file:line in function
                fr = [f for f in traceback.extract_tb(e.__traceback__) if "/app/" in f.filename.replace("\\", "/")]
                if fr:
                    where = f"{fr[-1].filename.rsplit('/', 1)[-1]}:{fr[-1].lineno} {fr[-1].name}"
            except Exception:  # noqa: BLE001
                pass
            said = " ".join(re.sub(r"@_user_\d+", " ", text).split())[:120]
            err = f"{type(e).__name__}: {str(e)[:200]}"
            self.alerts.fault(f"⚠️ 机器人处理消息时出现未捕获错误（没有做任何修改）\n错误：{err}\n位置：{where or '-'}\n"
                               f"指令：{said}\n{self.lark.who(ctx.requester, ctx.chat_id)}\n消息 ID：{ctx.message_id}")
            try:
                self.lark.reply(ctx.message_id, f"机器人处理这条消息时出错了（{type(e).__name__}），已把详情发给管理员，没有做任何修改。请稍后再试。")
            except Exception:  # noqa: BLE001 - the user notice is best effort
                log.exception("could not tell the requester about the error")

    def _submit(self, pool, fn, *args) -> None:
        """Run a background task in `pool`; an exception that gets out of it is reported to the owner, never lost."""
        def run() -> None:
            try:
                fn(*args)
            except Exception as e:  # noqa: BLE001
                log.exception("background task %s failed", getattr(fn, "__name__", fn))
                try:
                    self.alerts.fault(f"⚠️ 机器人后台任务出错（没有做任何修改）\n错误：{type(e).__name__}: {str(e)[:200]}\n任务：{getattr(fn, '__name__', fn)}")
                except Exception:  # noqa: BLE001
                    log.exception("could not report the background task failure")
        pool.submit(run)

    def _query_full(self, open_id: str) -> bool:
        """Full name and phone in a 查询 card only for admins and the IT group; everyone else gets them masked
        (QUERY_MASK_OPEN_USERS=false turns the masking off)."""
        if not self.cfg.query_mask_open_users:
            return True
        return self._sender_allowed(open_id) or self._it_member(open_id)

    def _query_many(self, r: Route, ctx: Ctx) -> None:
        """One lookup per line of the message: a card for each person found, one summary for the numbers that failed."""
        if len(r.targets) > MAX_QUERY_TARGETS:
            return self.lark.reply(ctx.message_id, f"一次最多查 {MAX_QUERY_TARGETS} 个号码，你发了 {len(r.targets)} 个，请分批。")
        failed, found = [], 0
        full = self._query_full(ctx.requester)
        for phone, job in r.targets:
            out, card = self.query.run(phone, ctx, job, full=full)
            if card:
                found += 1
                self._send_card(ctx, card)
            elif out.kind == ESCALATE:                       # DMS trouble: no point asking nine more times
                return self._deliver(out, ctx, r, what="查询")
            else:
                failed.append(f"· {job or phone}：{out.text}")
        if found:
            self.lark.react(ctx.message_id)
        summary = f"共 {len(r.targets)} 个号码，查到 {found} 个。" + ("\n没查到 / 有问题的：\n" + "\n".join(failed) if failed else "")
        self.lark.reply(ctx.message_id, summary)

    def _undo_menu_grant(self, ctx: Ctx, r: Route) -> bool:
        """A bare 撤回 whose newest change is a 加菜单权限 the bot remembers: open the 减权限 confirm card for exactly the
        people it really added the menu to (not for those who already had it). True = handled."""
        try:
            last = self.undo_store.latest_by(ctx.requester)
        except Exception:  # noqa: BLE001
            return False
        p = last.before if last and last.state == "noundo" and last.feature == "menu_grant" else None
        if not (p and p.get("who") and p.get("mid") and p.get("st") is not None):
            return False
        try:                                              # a bare 撤回 days later must not take a menu away
            from datetime import datetime, timezone
            if (datetime.now(timezone.utc) - datetime.strptime(last.ts, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)).total_seconds() > 2 * 3600:
                return False
        except ValueError:
            return False
        denied = self._access(self.cfg.grant, ctx.chat_id, ctx.requester, "grant")
        if denied or not self.cfg.grant.enabled or not ctx.private:
            self._deliver(Outcome(NOOP, denied or "撤销加菜单权限只能在和机器人的私聊里做。"), ctx, r, what="撤回")
            return True
        phones = tuple(str(x) for x in p["who"])
        out, plan = self.grant.prepare("", "", ctx, r.dry, phones, picked=(int(p["st"]), int(p["mid"])), remove=True)
        if out.kind == CONFIRM and plan:
            nonce = uuid.uuid4().hex
            card = grant_card(plan, ctx, r.dry or self.cfg.grant.dry_run, nonce, phones, True)
            if p.get("ids"):                         # take away exactly what that add created (kept server-side: card values are small)
                with self._lock:
                    self._undo_ids[nonce] = json.dumps(p["ids"])
                    while len(self._undo_ids) > 100:
                        self._undo_ids.pop(next(iter(self._undo_ids)))
                for el in card["elements"]:
                    for btn in el.get("actions") or []:
                        if isinstance(btn.get("value"), dict) and btn["value"].get("act") == "grant":
                            btn["value"]["un"] = nonce
            self._send_card(ctx, card)
        else:
            self._deliver(out, ctx, r, what="撤回加菜单权限")
        return True

    def _staff_pick_card(self, out: StaffChoice, ctx: Ctx) -> dict:
        """Several active employees share the number: one button per person with what DMS shows for them. A tap re-runs
        the same command for that person (act staff_pick); nothing is changed by the tap itself."""
        nonce = uuid.uuid4().hex
        with self._lock:
            self._picks[nonce] = _CUR_TEXT.get()
            while len(self._picks) > 200:
                self._picks.pop(next(iter(self._picks)))
        els = [{"tag": "div", "text": {"tag": "lark_md", "content": f"**{out.text}**\n点选后会接着做你刚才发的指令（还会再弹确认卡，确认后才修改）："}}]
        for s in out.options:
            els.append({"tag": "div", "text": {"tag": "lark_md", "content":
                        f"**{s.name or s.name_masked}**　员工ID {s.user_no}\n手机 {s.phone or s.phone_masked}\n"
                        f"组织 {s.group_names or '-'}\n岗位 {s.post_name or '-'}"}})
            els.append({"tag": "action", "actions": [{
                "tag": "button", "type": "primary", "text": {"tag": "plain_text", "content": f"处理 {s.user_no}"},
                "value": {"act": "staff_pick", "requester": ctx.requester, "uid": s.user_id_str, "nonce": nonce,
                          "private": ctx.private, "ts": int(time.time())}}]})
        return {"config": {"wide_screen_mode": True},
                "header": {"title": {"tag": "plain_text", "content": "有多个同号员工，处理哪一个？"}, "template": "blue"},
                "elements": els}

    def _fleet_suggest_card(self, out: FleetSuggest, ctx: Ctx) -> dict:
        """The typed 车队 name matches nothing: one button per look-alike. A tap re-runs the command with that name
        (act staff_pick); the confirm card still follows, nothing changes on the tap."""
        base = _CUR_TEXT.get()
        els = [{"tag": "div", "text": {"tag": "lark_md", "content":
                (out.headline or (f"**没有找到车队「{out.word}」。你是不是想选：**\n" if out.label == "车队" else
                                  f"**岗位「{out.word}」匹配到多个，请选一个：**\n")) + "点选后会接着做你刚才的指令（还会弹确认卡）："}}]
        buttons = []
        for name in out.options:
            nonce = uuid.uuid4().hex
            text = re.sub(re.escape(out.word), lambda _m, n=name: n, base, count=1, flags=re.I) if re.search(
                re.escape(out.word), base, re.I) else f"{base} {name}"
            with self._lock:
                self._picks[nonce] = text
                while len(self._picks) > 200:
                    self._picks.pop(next(iter(self._picks)))
            buttons.append({"tag": "button", "type": "primary", "text": {"tag": "plain_text", "content": name},
                            "value": {"act": "staff_pick", "requester": ctx.requester, "uid": "", "nonce": nonce,
                                      "private": ctx.private, "ts": int(time.time())}})
        els.append({"tag": "action", "actions": buttons})
        return {"config": {"wide_screen_mode": True},
                "header": {"title": {"tag": "plain_text", "content": f"选一个{out.label}"}, "template": "orange"}, "elements": els}

    def _swap_pick_card(self, out: SwapChoice, ctx: Ctx) -> dict:
        """He holds several fleets: one button per fleet to replace. A tap re-runs the command with that fleet's name
        added (act staff_pick), which then shows the normal confirm card; the tap itself changes nothing."""
        base, s, new = _CUR_TEXT.get(), out.staff, out.new
        els = [{"tag": "div", "text": {"tag": "lark_md", "content":
                f"**{s.name or s.name_masked}（员工ID {s.user_no}）现在挂在 {len(out.options)} 个车队，要把哪一个换成 {new.name}？**\n"
                "只会换你点的这一个，其他车队不动。点选后还会弹确认卡，确认后才修改："}}]
        buttons = []
        for i, (g, posts) in enumerate(out.options):
            nonce = uuid.uuid4().hex
            with self._lock:
                self._picks[nonce] = f"{base} {g.name}"
                while len(self._picks) > 200:
                    self._picks.pop(next(iter(self._picks)))
            label = f"{g.name}（{'、'.join(posts)}）" if posts else g.name
            buttons.append({"tag": "button", "type": "primary", "text": {"tag": "plain_text", "content": f"换掉 {label}"},
                            "value": {"act": "staff_pick", "requester": ctx.requester, "uid": s.user_id_str, "nonce": nonce,
                                      "private": ctx.private, "ts": int(time.time())}})
        els.append({"tag": "action", "actions": buttons})
        return {"config": {"wide_screen_mode": True},
                "header": {"title": {"tag": "plain_text", "content": "换车队：换掉哪一个？"}, "template": "orange"},
                "elements": els}

    def _do_staff_pick(self, chat_id: str, card_msg: str, requester: str, value: dict) -> None:
        text = self._picks.get(value.get("nonce", ""))
        if not text:
            return self.lark.send(chat_id, "text", {"text": f'<at user_id="{requester}"></at> 这张卡片已失效，请重新发指令。'})
        tok = PICK.set(str(value.get("uid") or ""))
        try:
            self._handle(Ctx(requester, chat_id, str(value.get("qid") or card_msg), private=bool(value.get("private"))), text)
        finally:
            PICK.reset(tok)

    def _reroute(self, r: Route, ctx: Ctx | None = None) -> Route:
        """`加权限 <手机号> <组织> <岗位>` means roles, not menus: with phone numbers and no menu system named,
        hand it to the organisation/post feature (that feature's own whitelist then applies)."""
        if r.feature == GRANT and (r.remove or r.menu_only):
            return r                       # 减权限 is never a roles request; 加菜单权限 / 加功能 is menus for internal staff: no DMS lookups here
        if r.feature in (FLEET, GRANT) and ctx is not None and all(
                self._access(self._fcfg(f), ctx.chat_id, ctx.requester, _KEY[f]) for f in (FLEET, GRANT)):
            return r                       # allowed for neither: no DMS lookup, the access check below answers
        if r.feature == FLEET and r.words:                         # a bare "add" that names a menu system is 加权限
            try:
                text = " ".join(r.words)
                if self.grant.names_menu_system(text) or (
                        (r.phones or r.phone) and not self.grant.names_org(text) and self.grant.menu_known(text, exact_only=True)):
                    phones = r.phones or ((r.phone,) if r.phone else ())
                    if phones:
                        return Route(GRANT, None, dry=r.dry, rest=" ".join(r.words), phones=phones, words=r.words)
                    return Route(GRANT, None, dry=r.dry, site=r.words[0], rest=" ".join(r.words[1:]), words=r.words)
            except Exception:  # noqa: BLE001 - DMS hiccup: stay with the organisation/post feature
                log.exception("could not tell menu system from organisation")
            return r
        if r.feature != GRANT or not r.phones:
            return r
        try:
            if self.grant.names_menu_system(r.rest) or self.grant.menu_found_with_system_hint(r.rest):
                return r                                           # a system is named
            one = len(r.phones) == 1 and not looks_like_phone(r.phones[0])
            if not one and not all(looks_like_phone(p) for p in r.phones):
                return r                                           # several employee numbers: the menu feature
            if one and not self.grant.names_org(r.rest):
                return r                                           # 加权限 <工号> <菜单名>: stays the menu feature
            if not self.grant.names_org(r.rest) and self.grant.menu_known(r.rest):
                return r                                           # 加权限 <手机号> 中心看板: a menu in some system
        except Exception:  # noqa: BLE001 - DMS hiccup: keep the menu feature, its own handler will report it
            log.exception("could not tell menu system from organisation")
            return r
        if one:                                                    # 加权限 内部 501059 EWR.H 调度组长: an employee number + organisation + post
            return Route(FLEET, None, dry=r.dry, job=r.phones[0], words=tuple(r.rest.split()), scope=r.scope)
        return Route(FLEET, r.phones[0], dry=r.dry, phones=r.phones, words=tuple(r.rest.split()), scope=r.scope)

    def _deliver(self, out: Outcome, ctx: Ctx, r: Route | None, *, phone: str = "", what: str = "") -> None:
        """Reply to the requester; react on success; DM the owner on anomalies."""
        if isinstance(out, FleetSuggest) and out.options and _CUR_TEXT.get():
            return self._send_card(ctx, self._fleet_suggest_card(out, ctx))
        if isinstance(out, SwapChoice) and out.options and _CUR_TEXT.get():
            return self._send_card(ctx, self._swap_pick_card(out, ctx))
        if isinstance(out, StaffChoice) and out.options and _CUR_TEXT.get():
            return self._send_card(ctx, self._staff_pick_card(out, ctx))
        if out.kind in (DONE, NOOP):
            self.lark.react(ctx.message_id)
        self.lark.reply(ctx.message_id, self._public(out))
        if out.kind in (NOTFOUND, INVALID, DENIED) and not ctx.auto:          # no result for the asker: counted for the hourly digest
            self.alerts.note(out.kind, (r.feature if r else what) or "-", out.text, _CUR_TEXT.get(), (ctx.requester, ctx.chat_id))
        if out.kind == DENIED and out.text.startswith("DMS 提示请求过于频繁"):
            self.alerts.fault(f"⚠️ DMS 提示请求过于频繁（限流），这条没有执行\n功能：{(r.feature if r else what) or '-'}\n"
                              f"{self.lark.who(ctx.requester, ctx.chat_id)}")
        if out.kind == ESCALATE:
            phone = phone or (r.phone if r and r.phone else "")
            what = what or (f"{r.feature} " + (STATUS_NAME.get(r.status, "") if r.feature == STATUS else "") if r else "")
            self.alerts.fault(f"⚠️ 需人工处理：{out.owner_note}\n功能：{what.strip()} 手机 {phone or '-'}\n"
                f"{self.lark.who(ctx.requester, ctx.chat_id)}\n消息 ID：{ctx.message_id}")

    # ------------------------------------------------------------------ card callback
    def on_card(self, data: P2CardActionTrigger) -> P2CardActionTriggerResponse:
        ev = data.event
        value = ev.action.value or {}
        clicker, chat_id, card_msg = ev.operator.open_id, ev.context.open_chat_id, ev.context.open_message_id

        def toast(kind: str, text: str) -> P2CardActionTriggerResponse:
            return P2CardActionTriggerResponse({"toast": {"type": kind, "content": text}})

        act = value.get("act")
        if act == CANCEL_ACT:
            return self._on_cancel(value, clicker, chat_id, card_msg, toast)
        if act == "menu_pick":
            return self._on_menu_pick(value, clicker, chat_id, card_msg, toast)
        if act == "create_kind":                     # the drop-down of 创建账号: its choice arrives as action.option
            return self._on_create_kind(value, str(getattr(ev.action, "option", "") or value.get("option") or ""), clicker, chat_id, card_msg, toast)
        # a form carries the id of the message that opened it (`qid`): what the form leads to (confirm card, result) is about THAT
        # message, so the 完成 emoji lands on it after the real write, not on the form
        orig = str(value.get("qid") or card_msg) if value.get("key") != "recall_msg" else card_msg
        if act == "menu_form":
            return self._on_menu_form(value, getattr(ev.action, "form_value", None) or {}, clicker, chat_id, orig, toast)
        if act == "create_form":
            return self._on_create_step(act, value, getattr(ev.action, "form_value", None) or {}, clicker, chat_id, orig, toast)
        if act == "ext_form":
            return self._on_ext_step(value, getattr(ev.action, "form_value", None) or {}, clicker, chat_id, orig, toast)
        if act == "create_ext":                      # the post and the 多人派送 switch come with the click (a form_submit)
            fv = getattr(ev.action, "form_value", None) or {}
            value = {**value, "post": str(fv.get("post") or ""), "multi": str(fv.get("multi") or "0")}
        if act == "undo_open":
            return self._on_undo_open(value, clicker, chat_id, card_msg, toast)
        if act == "query_menus":
            return self._on_query_menus(value, clicker, chat_id, card_msg, toast)
        if act not in ("reset", "grant", "grant_pick", "grant_multi", "fleet", "fleet_rm", "fleet_multi", "fleet_swap", "driver_first", "multi", "multi_batch", "fleet_batch", "internal_post", "status", "status_batch", "undo", "create", "create_ext", "create_emp", "bulk_resign", "swap_batch", "staff_pick", "change_phone"):
            return toast("error", "未知操作")
        if clicker != value.get("requester"):
            return toast("error", "只有发起人本人可以确认。")
        fcfg = {"grant": self.cfg.grant, "grant_pick": self.cfg.grant, "grant_multi": self.cfg.grant, "fleet": self.cfg.fleet, "fleet_rm": self.cfg.fleet, "fleet_multi": self.cfg.fleet, "fleet_swap": self.cfg.fleet, "swap_batch": self.cfg.fleet, "driver_first": self.cfg.fleet, "multi": self.cfg.fleet, "multi_batch": self.cfg.fleet, "fleet_batch": self.cfg.fleet, "internal_post": self.cfg.fleet,
                "staff_pick": self.cfg.fleet, "undo": self.cfg.fleet, "status": self.cfg.status, "status_batch": self.cfg.status, "bulk_resign": self.cfg.status, "create": self.cfg.create, "create_ext": self.cfg.create, "create_emp": self.cfg.create, "change_phone": self.cfg.change_phone}.get(act, self.cfg.reset)
        denied = None if self._owner_fwd(act == "reset", value, clicker) else self._access(fcfg, chat_id, clicker, _ACT_KEY.get(act, ""))
        if denied or not fcfg.enabled:
            return toast("error", denied or "该功能暂未开通。")
        issued = float(value.get("ts") or 0)                 # a card without a timestamp predates this rule: expired
        if self.cfg.card_ttl_s > 0 and time.time() - issued > self.cfg.card_ttl_s:
            return toast("error", f"这张卡片已过期（超过 {max(1, self.cfg.card_ttl_s // 60)} 分钟），请重新发起。")
        key = f"{card_msg}:{value.get('nonce') if act in ('grant', 'grant_pick', 'grant_multi', 'staff_pick', 'fleet', 'fleet_rm', 'fleet_multi', 'fleet_swap', 'driver_first', 'multi_batch', 'fleet_batch', 'swap_batch', 'internal_post', 'status', 'status_batch', 'bulk_resign', 'undo', 'create', 'create_ext', 'create_emp', 'change_phone') or value.get('nonce') else value.get('uid', '')}"
        with self._lock:
            if key in self._cancelled:
                return toast("info", "这个请求已经取消，没有执行。")
            if key in self._done:
                return toast("info", "已处理过，请勿重复点击。")
            self._done.add(key)
        # must answer within ~3s
        job = {"grant": self._do_grant, "grant_pick": self._do_grant_pick, "grant_multi": self._do_grant_multi, "fleet": self._do_fleet, "fleet_rm": self._do_fleet,
               "fleet_multi": self._do_fleet_multi, "fleet_swap": self._do_fleet_swap, "driver_first": self._do_driver_first, "multi": self._do_multi, "multi_batch": self._do_multi_batch, "fleet_batch": self._do_fleet_batch, "internal_post": self._do_internal_post, "swap_batch": self._do_swap_batch, "status": self._do_status, "status_batch": self._do_status_batch, "undo": self._do_undo,
               "create": self._do_create, "create_ext": self._do_create_ext, "create_emp": self._do_create_emp, "bulk_resign": self._do_bulk_resign, "staff_pick": self._do_staff_pick, "change_phone": self._do_change_phone}.get(act, self._do_reset)
        self._pool.submit(self._guarded, job, chat_id, card_msg, clicker, value)
        return toast("info", "处理中，结果稍后在群里通知。")

    def _on_undo_open(self, value: dict, clicker: str, chat_id: str, card_msg: str, toast) -> P2CardActionTriggerResponse:
        """The 撤回这一步 button of a success card. Opens the normal confirm card for the clicker; changes nothing.
        Allowed: the person who made the change, the owner / BOT_ALLOWED_OPEN_IDS, the IT group."""
        if not (clicker == value.get("requester") or self._sender_allowed(clicker) or self._it_member(clicker)):
            return toast("error", "只有发起人、IT 组或管理员可以撤回。")
        denied = self._access(self.cfg.fleet, chat_id, clicker, "fleet")
        if denied or not self.cfg.fleet.enabled:
            return toast("error", denied or "该功能暂未开通。")
        issued = float(value.get("ts") or 0)
        if self.cfg.card_ttl_s > 0 and time.time() - issued > self.cfg.card_ttl_s:
            return toast("error", "这个按钮已过期，请直接发「撤回」。")
        if not self.limiter.allow(clicker):
            return toast("error", "操作过于频繁，请稍后再试。")
        key = f"{card_msg}:open:{clicker}"
        with self._lock:
            if key in self._done:
                return toast("info", "已经弹出过确认卡了。")
            self._done.add(key)
        self._submit(self._pool, self._open_undo, chat_id, card_msg, clicker, value)
        return toast("info", "正在打开撤回确认卡…")

    def _on_query_menus(self, value: dict, clicker: str, chat_id: str, card_msg: str, toast) -> P2CardActionTriggerResponse:
        """The 查看菜单权限 button of a query card: read-only, asker only, same access rule as 查询."""
        if clicker != value.get("requester"):
            return toast("error", "只有发起人本人可以查看。")
        denied = self._access(self.cfg.query, chat_id, clicker, "query")
        if denied or not self.cfg.query.enabled:
            return toast("error", denied or "该功能暂未开通。")
        issued = float(value.get("ts") or 0)
        if self.cfg.card_ttl_s > 0 and time.time() - issued > self.cfg.card_ttl_s:
            return toast("error", "这张卡片已过期，请重新查询。")
        uid = str(value.get("uid") or "")
        if not uid:
            return toast("error", "缺少查询对象，请重新查询。")
        if not self.limiter.allow(clicker):
            return toast("error", "操作过于频繁，请稍后再试。")
        key = f"{card_msg}:menus:{uid}"
        with self._lock:
            if key in self._done:
                return toast("info", "已经发出来了，请看下面。")
            self._done.add(key)
        self._submit(self._slow_pool, self._send_query_menus, chat_id, card_msg, clicker, uid, str(value.get("who") or ""))
        return toast("info", "正在读取菜单权限…")

    def _send_query_menus(self, chat_id: str, card_msg: str, requester: str, uid: str, who: str) -> None:
        try:
            card = self.query.menus_card(uid, who)
            if not self.lark.send(chat_id, "interactive", card):
                self._safe_reply(card_msg, "菜单权限卡片没能发出来（飞书拒绝了），请稍后再试。")
        except DmsAuthError as e:
            self.alerts.fault(f"⚠️ 查看菜单权限时 DMS 登录失效：{e}")
            self._safe_reply(card_msg, "DMS 登录已失效，已通知管理员，请稍后再试。")
        except Exception:  # noqa: BLE001
            log.exception("menu view failed")
            self._safe_reply(card_msg, "读取菜单权限时出错了，请稍后再试，或到 DMS 页面查看。")

    _OF = {"reset": ("reset_pwd", "重置密码"), "grant": ("menu_grant", "批量加菜单权限"), "grant_multi": ("menu_grant", "批量加多个菜单权限"), "fleet": ("fleet_add", "添加组织/岗位"),
           "fleet_rm": ("fleet_add", "移除岗位"), "fleet_multi": ("fleet_add", "修改岗位"), "fleet_swap": ("fleet_add", "换车队"), "swap_batch": ("fleet_add", "批量换车队"), "driver_first": ("fleet_add", "Driver 置顶"), "multi": ("multi_delivery", "多人派送"), "multi_batch": ("multi_delivery", "批量多人派送"), "fleet_batch": ("fleet_add", "批量添加/移除岗位"), "internal_post": ("fleet_add", "内部员工添加/移除岗位"),
           "status": ("status", "改在职状态"), "status_batch": ("status", "批量改在职状态"), "bulk_resign": ("status", "批量离职"), "undo": ("undo", "撤回操作"), "create": ("create_staff", "创建账号"), "create_ext": ("create_external", "创建外部员工"), "create_emp": ("create_employee", "创建内部员工"),
           "change_phone": ("change_phone", "改手机号")}

    BUSY_FILE = os.getenv("BOT_BUSY_FILE", ".bot-busy")

    def _publish_busy(self) -> None:
        """What the bot is writing right now, one line per running card job, in a small file the update script reads: it will not
        restart a bot that is half way through a batch. Empty file = idle. Called whenever a job starts or ends (events, no polling)."""
        try:
            with self._busy_lock:
                text = "".join(f"{label}\n" for label in self._busy.values())
                tmp = self.BUSY_FILE + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(text)
                os.replace(tmp, self.BUSY_FILE)
        except Exception:  # noqa: BLE001 - the marker is a courtesy for the update script
            log.exception("could not write the busy file")

    def _guarded(self, job, chat_id: str, card_msg: str, clicker: str, value: dict) -> None:
        """Run a card job; an exception that gets out of it (after the DMS write, say) must not vanish with the thread."""
        token = object()
        with self._busy_lock:
            self._busy[token] = str(self._OF.get(value.get("act"), ("", value.get("act") or "操作"))[1])
        self._publish_busy()
        try:
            job(chat_id, card_msg, clicker, value)
        except Exception as e:  # noqa: BLE001
            log.exception("card job %s failed", getattr(job, "__name__", job))
            try:
                self.alerts.fault(f"⚠️ 卡片操作执行中出错（可能已部分写入，请到 DMS 核对）\n错误：{type(e).__name__}: {str(e)[:200]}\n"
                                   f"操作：{value.get('act')}\n{self.lark.who(clicker, chat_id)}")
                self.lark.send(chat_id, "text", {"text": f'<at user_id="{clicker}"></at> 处理时出错了（{type(e).__name__}），'
                                                         "已通知管理员核对，请不要重复点。"})
            except Exception:  # noqa: BLE001
                log.exception("could not report the card job failure")
        finally:
            with self._busy_lock:
                self._busy.pop(token, None)
            self._publish_busy()

    def _owner_fwd(self, is_reset: bool, value: dict, clicker: str) -> bool:
        """A 重置密码 card the bot built for the OWNER from someone else's request: the owner may press it in their DM
        (no chat whitelist applies to a DM with the owner). Nobody else can: the requester check still applies."""
        return bool(is_reset and isinstance(value.get("fwd"), dict) and self.cfg.owner_open_id
                    and clicker.lower() == self.cfg.owner_open_id.lower())

    def _tell_asker(self, fwd: dict, text: str) -> None:
        try:
            self.lark.send(str(fwd["chat"]), "text", {"text": f'<at user_id="{fwd["by"]}"></at> {text}'})
        except Exception:  # noqa: BLE001 - courtesy only
            log.exception("could not tell the asker")

    def _on_cancel(self, value: dict, clicker: str, chat_id: str, card_msg: str, toast) -> P2CardActionTriggerResponse:
        """The requester withdraws a request before confirming it: nothing is executed, the card is replaced."""
        of = value.get("of")
        if of not in self._OF:
            return toast("error", "未知操作")
        if clicker != value.get("requester"):
            return toast("error", "只有发起人本人可以取消。")
        fcfg = {"grant": self.cfg.grant, "grant_multi": self.cfg.grant, "fleet": self.cfg.fleet, "fleet_rm": self.cfg.fleet, "fleet_multi": self.cfg.fleet, "fleet_swap": self.cfg.fleet, "swap_batch": self.cfg.fleet, "driver_first": self.cfg.fleet, "multi": self.cfg.fleet, "multi_batch": self.cfg.fleet, "fleet_batch": self.cfg.fleet, "internal_post": self.cfg.fleet,
                "undo": self.cfg.fleet, "status": self.cfg.status, "status_batch": self.cfg.status, "bulk_resign": self.cfg.status, "create": self.cfg.create, "create_ext": self.cfg.create, "create_emp": self.cfg.create,
                "change_phone": self.cfg.change_phone}.get(of, self.cfg.reset)
        denied = None if self._owner_fwd(of == "reset", value, clicker) else self._access(fcfg, chat_id, clicker, _ACT_KEY.get(of, ""))
        if denied or not fcfg.enabled:
            return toast("error", denied or "该功能暂未开通。")
        key = f"{card_msg}:{value.get('kid')}"
        with self._lock:
            if key in self._done:
                return toast("info", "已经确认并在执行，无法取消。")
            if key in self._cancelled:
                return toast("info", "已经取消过了。")
            self._cancelled.add(key)
        feature, name = self._OF[of]
        self.audit.log(feature=feature, event="cancelled", requester=clicker, chat_id=chat_id, message_id=card_msg)
        if isinstance(value.get("fwd"), dict):
            self._tell_asker(value["fwd"], "管理员看过你的重置密码请求，这次没有执行。需要的话请直接联系管理员。")
        return P2CardActionTriggerResponse({"toast": {"type": "info", "content": "已取消，没有做任何修改。"},
                                            "card": {"type": "raw", "data": cancelled_card(f"**{name}**")}})

    def _send_card(self, ctx: Ctx, card: dict) -> None:
        """Send a confirm card. Every button carries the id of the message that asked for it (`qid`), so that when the
        change is done the bot can put the 完成 emoji on the ORIGINAL question."""
        for el in card.get("elements") or []:
            for btn in (el.get("actions") or []) + (el.get("elements") or [] if el.get("tag") == "form" else []):
                if isinstance(btn.get("value"), dict):
                    btn["value"]["qid"] = ctx.message_id
        self.lark.send(ctx.chat_id, "interactive", card, reply_to=ctx.message_id)

    def _ack(self, out: Outcome, value: dict) -> None:
        """A change that went through: react with the 完成 emoji on the message that asked for it."""
        if out.kind == DONE and value.get("qid"):
            try:
                self.lark.react(str(value["qid"]))
            except Exception:  # noqa: BLE001 - the emoji is a courtesy, never fail the job over it
                log.exception("could not react on %s", value.get("qid"))

    @staticmethod
    def _public(out: Outcome) -> str:
        """The text for the chat. A failed DMS call shows what DMS itself answered (code and message), so the people in the
        chat can say what happened without asking the owner. Only DMS's own answer is added: never the token help text."""
        if out.kind == ESCALATE and out.text.startswith("DMS 调用失败") and out.owner_note:
            return f"{out.text}\n原因：{' '.join(str(out.owner_note).split())[:200]}"
        return out.text

    def _send_done(self, chat_id: str, requester: str, out: Outcome, uid: str = "") -> None:
        """The result message. A finished change that can be undone comes as a card with a 撤回这一步 button; the
        button only opens the usual confirm card (see `on_card`, act undo_open) and writes nothing."""
        entry = None
        if out.kind == DONE and uid:
            steps = self.undo_store.steps(uid, 1)
            entry = steps[0] if steps and steps[0].requester == requester else None
        if not entry:
            return self.lark.send(chat_id, "text", {"text": f'<at user_id="{requester}"></at> {self._public(out)}'})
        card = {"config": {"wide_screen_mode": True},
                "header": {"title": {"tag": "plain_text", "content": "已完成"}, "template": "green"},
                "elements": [
                    {"tag": "div", "text": {"tag": "lark_md", "content": f"<at id={requester}></at> {out.text}"}},
                    {"tag": "action", "actions": [{
                        "tag": "button", "type": "default", "text": {"tag": "plain_text", "content": "撤回这一步"},
                        "value": {"act": "undo_open", "requester": requester, "uid": uid, "eid": entry.id,
                                  "ts": int(time.time())}}]},
                    {"tag": "note", "elements": [{"tag": "plain_text", "content":
                        "点「撤回这一步」只会弹出确认卡，不会直接修改。发起人、IT 组和管理员可点。"}]}]}
        self.lark.send(chat_id, "interactive", card)

    def _open_undo(self, chat_id: str, card_msg: str, clicker: str, value: dict) -> None:
        ctx = Ctx(clicker, chat_id, card_msg)
        try:
            out, card = self.undo.prepare(None, ctx, self._sender_allowed(clicker) or self._it_member(clicker),
                                          uid=str(value["uid"]), eid=int(value["eid"]))
        except Exception:  # noqa: BLE001
            log.exception("undo open failed")
            out, card = Outcome(ESCALATE, "机器人内部错误，已转人工处理。", "undo prepare raised, see log"), None
        if card:
            self.lark.send(chat_id, "interactive", card)
        else:
            self.lark.send(chat_id, "text", {"text": f'<at user_id="{clicker}"></at> {out.text}'})
            if out.kind == ESCALATE:
                self.alerts.fault(f"⚠️ 需人工处理：{out.owner_note}\n功能：撤回操作\n{self.lark.who(clicker, chat_id)}")

    def _do_driver_first(self, chat_id: str, card_msg: str, requester: str, value: dict) -> None:
        ctx = Ctx(requester, chat_id, card_msg)
        try:
            out = self.driver_first.execute(value["uid"], int(value["gid"]), value.get("phone", ""), bool(value.get("dry")), ctx)
        except Exception:  # noqa: BLE001
            log.exception("driver first failed")
            out = Outcome(ESCALATE, "机器人内部错误，已转人工处理。", "driver_first execute raised, see log")
        self._send_done(chat_id, requester, out, value.get("uid", ""))
        self._ack(out, value)
        if out.kind == ESCALATE:
            self.alerts.fault(f"⚠️ 需人工处理：{out.owner_note}\n功能：Driver 置顶\n{self.lark.who(requester, chat_id)}")

    def _do_fleet_swap(self, chat_id: str, card_msg: str, requester: str, value: dict) -> None:
        ctx = Ctx(requester, chat_id, card_msg)
        try:
            out = self.fleet.execute_swap(value["uid"], int(value["gid"]), int(value["oid"]),
                                          [int(x) for x in value.get("pids") or []], value.get("phone", ""),
                                          bool(value.get("dry")), ctx)
        except Exception:  # noqa: BLE001
            log.exception("fleet swap failed")
            out = Outcome(ESCALATE, "机器人内部错误，已转人工处理。", "fleet execute_swap raised, see log")
        self._send_done(chat_id, requester, out, value.get("uid", ""))
        self._ack(out, value)
        if out.kind == ESCALATE:
            self.alerts.fault(f"⚠️ 需人工处理：{out.owner_note}\n功能：换车队\n"
                               f"{self.lark.who(requester, chat_id)}")

    def _do_fleet_multi(self, chat_id: str, card_msg: str, requester: str, value: dict) -> None:
        ctx = Ctx(requester, chat_id, card_msg)
        try:
            out = self.fleet.execute_multi(value["uid"], int(value["gid"]), [int(x) for x in value.get("adds") or []],
                                           [int(x) for x in value.get("rms") or []], value.get("phone", ""),
                                           bool(value.get("dry")), ctx)
        except Exception:  # noqa: BLE001
            log.exception("multi post change failed")
            out = Outcome(ESCALATE, "机器人内部错误，已转人工处理。", "fleet execute_multi raised, see log")
        self._send_done(chat_id, requester, out, value.get("uid", ""))
        self._ack(out, value)
        if out.kind == ESCALATE:
            self.alerts.fault(f"⚠️ 需人工处理：{out.owner_note}\n功能：修改岗位\n"
                               f"{self.lark.who(requester, chat_id)}")

    def _note_not_undoable(self, out: Outcome, feature: str, label: str, requester: str, value: dict,
                           payload: dict | None = None) -> None:
        """A finished change that 撤回 cannot take back: remember it, so a bare 撤回 does not undo an older step instead."""
        if out.kind != DONE or value.get("dry"):
            return
        try:
            self.undo_store.note(feature, requester, label, payload)
        except Exception:  # noqa: BLE001 - bookkeeping only
            log.exception("could not note a change that cannot be undone")

    def _do_create(self, chat_id: str, card_msg: str, requester: str, value: dict) -> None:
        ctx = Ctx(requester, chat_id, card_msg)
        try:
            out = self.create.execute(int(value["gid"]), int(value["pid"]), int(value["did"]),
                                      [str(x) for x in value.get("phones") or []], str(value.get("email", "")),
                                      bool(value.get("dry")), ctx, name=str(value.get("name") or ""),
                                      country=str(value.get("country") or "US"),
                                      more_post_ids=tuple(int(x) for x in value.get("more") or []))
        except Exception:  # noqa: BLE001
            log.exception("create staff failed")
            out = Outcome(ESCALATE, "机器人内部错误，已转人工处理。", "create_staff execute raised, see log")
        self._note_not_undoable(out, "create_staff", "创建账号", requester, value)
        self.lark.send(chat_id, "text", {"text": f'<at user_id="{requester}"></at> {out.text}'})
        self._ack(out, value)
        if out.kind == ESCALATE:
            self.alerts.fault(f"⚠️ 需人工处理：{out.owner_note}\n功能：创建账号\n"
                               f"{self.lark.who(requester, chat_id)}")

    def _prepare_swap_batch(self, ctx: Ctx, r: Route) -> None:
        try:
            out, plan = self.fleet.prepare_swap_batch(r.phones, r.words, ctx, r.dry)
        except Exception:  # noqa: BLE001
            log.exception("swap batch prepare failed")
            out, plan = Outcome(ESCALATE, "机器人内部错误，已转人工处理。", "swap batch prepare raised, see log"), None
        try:
            if out.kind == CONFIRM and plan:
                self._send_card(ctx, swap_batch_card(plan, ctx, r.dry or self.cfg.fleet.dry_run, uuid.uuid4().hex))
            else:
                self._deliver(out, ctx, r, what="批量换车队")
        finally:
            self._clear_working(ctx)                           # the 「正在处理」 card goes once the answer is out

    def _do_swap_batch(self, chat_id: str, card_msg: str, requester: str, value: dict) -> None:
        ctx = Ctx(requester, chat_id, card_msg)
        try:
            items = [tuple(i) for i in value.get("items") or [] if isinstance(i, (list, tuple)) and len(i) == 5]
            out = self.fleet.execute_swap_batch(items, bool(value.get("dry")), ctx,
                                                progress=Progress(self.lark, chat_id, "批量换车队", bool(value.get("dry"))))
        except Exception:  # noqa: BLE001
            log.exception("batch swap failed")
            out = Outcome(ESCALATE, "机器人内部错误，已转人工处理。", "swap batch raised, see log")
        self._send_done(chat_id, requester, out)
        self._ack(out, value)
        if out.kind == ESCALATE:
            self.alerts.fault(f"⚠️ 需人工处理：{out.owner_note}\n功能：批量换车队\n{self.lark.who(requester, chat_id)}")

    def _prepare_bulk_resign(self, ctx: Ctx, r: Route) -> None:
        try:
            out, plan = self.bulk_resign.prepare(r.site, r.rest, ctx, r.dry, kind=r.words[0] if r.words else "")
        except Exception:  # noqa: BLE001
            log.exception("bulk resign prepare failed")
            out, plan = Outcome(ESCALATE, "机器人内部错误，已转人工处理。", "bulk_resign prepare raised, see log"), None
        if out.kind == CONFIRM and plan:
            self._send_card(ctx, bulk_resign_card(plan, ctx, r.dry or self.cfg.status.dry_run, uuid.uuid4().hex))
        else:
            self._deliver(out, ctx, r, what="批量离职")

    def _do_bulk_resign(self, chat_id: str, card_msg: str, requester: str, value: dict) -> None:
        ctx = Ctx(requester, chat_id, card_msg)
        if not self._create_admin(requester):
            return self.lark.send(chat_id, "text", {"text": f'<at user_id="{requester}"></at> {ADMIN_ONLY}'})
        progress = Progress(self.lark, chat_id, "批量离职", bool(value.get("dry")))
        try:
            out = self.bulk_resign.execute(int(value["gid"]), str(value.get("prefix", "")), int(value.get("n", -1)), bool(value.get("dry")), ctx,
                                           str(value.get("kind", "")), str(value.get("scope", "group")), progress=progress)
        except Exception:  # noqa: BLE001
            log.exception("bulk resign failed")
            out = Outcome(ESCALATE, "机器人内部错误，已转人工处理。", "bulk_resign execute raised, see log")
        self._note_not_undoable(out, "bulk_resign", "批量离职", requester, value)
        self.lark.send(chat_id, "text", {"text": f'<at user_id="{requester}"></at> {out.text}'})
        self._ack(out, value)
        if out.kind == ESCALATE:
            self.alerts.fault(f"⚠️ 需人工处理：{out.owner_note}\n功能：批量离职\n{self.lark.who(requester, chat_id)}")

    def _do_create_emp(self, chat_id: str, card_msg: str, requester: str, value: dict) -> None:
        ctx = Ctx(requester, chat_id, card_msg)
        try:
            out = self.create_emp.execute(str(value.get("job", "")), str(value.get("phone", "")), int(value["gid"]), int(value["pid"]),
                                          int(value["did"]), bool(value.get("dry")), ctx)
        except Exception:  # noqa: BLE001
            log.exception("create employee failed")
            out = Outcome(ESCALATE, "机器人内部错误，已转人工处理。", "create_employee execute raised, see log")
        self._note_not_undoable(out, "create_employee", "创建内部员工", requester, value)
        self.lark.send(chat_id, "text", {"text": f'<at user_id="{requester}"></at> {out.text}'})
        self._ack(out, value)
        if out.kind == ESCALATE:
            self.alerts.fault(f"⚠️ 需人工处理：{out.owner_note}\n功能：创建内部员工\n{self.lark.who(requester, chat_id)}")

    def _do_create_ext(self, chat_id: str, card_msg: str, requester: str, value: dict) -> None:
        ctx = Ctx(requester, chat_id, card_msg)
        try:
            out = self.create_ext.execute(int(value["gid"]), int(value["post"]), str(value.get("name", "")),
                                          str(value.get("phone", "")), str(value.get("email", "")),
                                          value.get("multi") == "1", bool(value.get("dry")), ctx)
        except (KeyError, ValueError):
            out = Outcome(INVALID, "没有选岗位，没有创建账号，请重新发起。")
        except Exception:  # noqa: BLE001
            log.exception("create external staff failed")
            out = Outcome(ESCALATE, "机器人内部错误，已转人工处理。", "create_external execute raised, see log")
        self._note_not_undoable(out, "create_external", "创建外部员工", requester, value)
        self.lark.send(chat_id, "text", {"text": f'<at user_id="{requester}"></at> {out.text}'})
        self._ack(out, value)
        if out.kind == ESCALATE:
            self.alerts.fault(f"⚠️ 需人工处理：{out.owner_note}\n功能：创建外部员工\n"
                               f"{self.lark.who(requester, chat_id)}")

    def _do_undo(self, chat_id: str, card_msg: str, requester: str, value: dict) -> None:
        ctx = Ctx(requester, chat_id, card_msg)
        try:
            out = self.undo.execute(value["uid"], int(value["eid"]), ctx)
        except Exception:  # noqa: BLE001
            log.exception("undo failed")
            out = Outcome(ESCALATE, "机器人内部错误，已转人工处理。", "undo execute raised, see log")
        self.lark.send(chat_id, "text", {"text": f'<at user_id="{requester}"></at> {out.text}'})
        self._ack(out, value)
        if out.kind == ESCALATE:
            self.alerts.fault(f"⚠️ 需人工处理：{out.owner_note}\n功能：撤回操作\n"
                               f"{self.lark.who(requester, chat_id)}")

    def _do_multi(self, chat_id: str, card_msg: str, requester: str, value: dict) -> None:
        ctx = Ctx(requester, chat_id, card_msg)
        try:
            out = self.multi.execute(value["uid"], value.get("phone", ""), value["to"], bool(value.get("dry")), ctx)
        except Exception:  # noqa: BLE001
            log.exception("multi delivery change failed")
            out = Outcome(ESCALATE, "机器人内部错误，已转人工处理。", "multi execute raised, see log")
        self._send_done(chat_id, requester, out, value.get("uid", ""))
        self._ack(out, value)
        if out.kind == ESCALATE:
            self.alerts.fault(f"⚠️ 需人工处理：{out.owner_note}\n功能：多人派送\n{self.lark.who(requester, chat_id)}")

    def _status_batch(self, ctx: Ctx, r: Route) -> None:
        phones, problems, pinned = [], [], {}
        for _ph, x in r.targets:
            if looks_like_phone(x):
                phones.append(x)
                continue
            try:                                          # a driver's employee number (员工ID): his phone is read from DMS
                staff, phone, miss = self.fleet.staff_for_job(x, ctx, any_status=True)
            except Exception as e:  # noqa: BLE001
                log.exception("employee-number lookup failed")
                problems.append(f"{x}：DMS 调用失败（{str(e)[:80]}）")
                continue
            if miss:
                problems.append(f"{x}：{miss.text}")
            else:
                phones.append(phone)
                pinned[phone] = staff
        if len(phones) + len(problems) > 20:
            return self.lark.reply(ctx.message_id, f"一次最多 20 个人，你发了 {len(phones) + len(problems)} 个，请分批。")
        out, plan = self.status.prepare_batch(phones, r.status, ctx, r.dry, pinned=pinned) if phones else (Outcome(INVALID, "没有可以执行的人："), None)
        if plan and problems:
            plan = dataclasses.replace(plan, problems=tuple(problems) + plan.problems)
        if out.kind == CONFIRM and plan:
            self._send_card(ctx, status_batch_card(plan, ctx, r.dry or self.cfg.status.dry_run, uuid.uuid4().hex))
        else:
            if problems:
                out = Outcome(INVALID, out.text + ("\n" if out.text.endswith("：") is False else "\n") + "\n".join(f"· {x}" for x in problems))
            self._deliver(out, ctx, r, what="批量改在职状态")

    def _do_status_batch(self, chat_id: str, card_msg: str, requester: str, value: dict) -> None:
        ctx = Ctx(requester, chat_id, card_msg)
        try:
            items = [tuple(i) for i in value.get("items") or [] if isinstance(i, (list, tuple)) and len(i) == 2]
            out = self.status.execute_batch(items, str(value.get("to", "")), bool(value.get("dry")), ctx,
                                            progress=Progress(self.lark, chat_id, "批量改在职状态", bool(value.get("dry"))))
        except Exception:  # noqa: BLE001
            log.exception("batch status change failed")
            out = Outcome(ESCALATE, "机器人内部错误，已转人工处理。", "status batch raised, see log")
        self._send_done(chat_id, requester, out)
        self._ack(out, value)
        if out.kind == ESCALATE:
            self.alerts.fault(f"⚠️ 需人工处理：{out.owner_note}\n功能：批量改在职状态\n{self.lark.who(requester, chat_id)}")

    def _internal_post(self, ctx: Ctx, r: Route, hit: InternalOnly) -> None:
        """添加 / 移除 岗位 for an INTERNAL employee: owner and grant admins only (it hands out permissions to company staff)."""
        if not self._grant_admin(ctx.requester):
            self.alerts.note(DENIED, r.feature, "内部员工加岗位：没有权限", _CUR_TEXT.get(), (ctx.requester, ctx.chat_id))
            return self.lark.reply(ctx.message_id, hit.text.split("\n添加/移除岗位")[0].split("添加/移除岗位")[0].rstrip()
                                   + "\n给内部员工加 / 移除岗位只有管理员可以操作，请找管理员（IT）。")
        out, plan = self.internal_posts.prepare(hit.staff, r.words, ctx, r.dry, remove=r.feature == FLEET_REMOVE)
        if out.kind == CONFIRM and plan:
            make = internal_multi_card if isinstance(plan, MultiOrgPlan) else internal_post_card
            self._send_card(ctx, make(plan, ctx, r.dry or self.cfg.fleet.dry_run, uuid.uuid4().hex))
        else:
            self._deliver(out, ctx, r, what="内部员工添加/移除岗位")

    def _do_internal_post(self, chat_id: str, card_msg: str, requester: str, value: dict) -> None:
        ctx = Ctx(requester, chat_id, card_msg)
        if not self._grant_admin(requester):
            return self.lark.send(chat_id, "text", {"text": f'<at user_id="{requester}"></at> 给内部员工加 / 移除岗位只有管理员可以操作。'})
        try:
            if value.get("pairs"):
                out = self.internal_posts.execute_multi(value["uid"], [(int(g), int(p)) for g, p in value["pairs"]],
                                                        value.get("phone", ""), bool(value.get("dry")), ctx, bool(value.get("rm")))
            else:
                out = self.internal_posts.execute(value["uid"], int(value["gid"]), int(value["pid"]), value.get("phone", ""),
                                                  bool(value.get("dry")), ctx, bool(value.get("rm")))
        except Exception:  # noqa: BLE001
            log.exception("internal post change failed")
            out = Outcome(ESCALATE, "机器人内部错误，已转人工处理。", "internal post execute raised, see log")
        if getattr(out, "card", None):
            self.lark.send(chat_id, "interactive", out.card)
        else:
            self._send_done(chat_id, requester, out, value.get("uid", ""))
        self._ack(out, value)
        if out.kind == ESCALATE:
            self.alerts.fault(f"⚠️ 需人工处理：{out.owner_note}\n功能：内部员工添加/移除岗位\n{self.lark.who(requester, chat_id)}")

    def _do_fleet_batch(self, chat_id: str, card_msg: str, requester: str, value: dict) -> None:
        ctx = Ctx(requester, chat_id, card_msg)
        try:
            items = [tuple(i) for i in value.get("items") or [] if isinstance(i, (list, tuple)) and len(i) in (5, 6)]
            out = self.fleet.execute_batch(items, bool(value.get("dry")), ctx, allow_internal=self._grant_admin(requester),
                                           progress=Progress(self.lark, chat_id, "批量添加 / 移除岗位", bool(value.get("dry"))))
        except Exception:  # noqa: BLE001
            log.exception("batch fleet change failed")
            out = Outcome(ESCALATE, "机器人内部错误，已转人工处理。", "fleet batch raised, see log")
        self._send_done(chat_id, requester, out)
        self._ack(out, value)
        if out.kind == ESCALATE:
            self.alerts.fault(f"⚠️ 需人工处理：{out.owner_note}\n功能：批量添加/移除岗位\n{self.lark.who(requester, chat_id)}")

    def _do_multi_batch(self, chat_id: str, card_msg: str, requester: str, value: dict) -> None:
        ctx = Ctx(requester, chat_id, card_msg)
        try:
            items = [(str(i[0]), str(i[1])) for i in value.get("items") or [] if isinstance(i, (list, tuple)) and len(i) == 2]
            out = self.multi.execute_batch(items, value["to"], bool(value.get("dry")), ctx,
                                           progress=Progress(self.lark, chat_id, "批量多人派送", bool(value.get("dry"))))
        except Exception:  # noqa: BLE001
            log.exception("batch multi delivery change failed")
            out = Outcome(ESCALATE, "机器人内部错误，已转人工处理。", "multi batch raised, see log")
        self._send_done(chat_id, requester, out)
        self._ack(out, value)
        if out.kind == ESCALATE:
            self.alerts.fault(f"⚠️ 需人工处理：{out.owner_note}\n功能：批量多人派送\n{self.lark.who(requester, chat_id)}")

    def _do_change_phone(self, chat_id: str, card_msg: str, requester: str, value: dict) -> None:
        """The 确认并发送验证码 button: text the code to the new number; the change itself waits for 「验证码 1234」."""
        ctx = Ctx(requester, chat_id, card_msg)
        plan = ChangePlan(str(value["uid"]), str(value.get("no", "")), "", str(value["old"]), str(value["new"]))
        try:
            out = self.change_phone.send_code(plan, ctx)
        except Exception:  # noqa: BLE001
            log.exception("change phone: sending the code failed")
            out = Outcome(ESCALATE, "机器人内部错误，已转人工处理。", "change_phone send_code raised, see log")
        self._send_done(chat_id, requester, out, value.get("uid", ""))
        if out.kind == ESCALATE:
            self.alerts.fault(f"⚠️ 需人工处理：{out.owner_note}\n功能：改手机号（发验证码）\n"
                               f"{self.lark.who(requester, chat_id)}")

    def _do_status(self, chat_id: str, card_msg: str, requester: str, value: dict) -> None:
        ctx = Ctx(requester, chat_id, card_msg)
        try:
            out = self.status.execute(value["uid"], value.get("phone", ""), value["to"], bool(value.get("dry")), ctx)
        except Exception:  # noqa: BLE001
            log.exception("status change failed")
            out = Outcome(ESCALATE, "机器人内部错误，已转人工处理。", "status execute raised, see log")
        self._send_done(chat_id, requester, out, value.get("uid", ""))
        self._ack(out, value)
        if out.kind == ESCALATE:
            self.alerts.fault(f"⚠️ 需人工处理：{out.owner_note}\n功能：改在职状态\n"
                               f"{self.lark.who(requester, chat_id)}")

    def _do_fleet(self, chat_id: str, card_msg: str, requester: str, value: dict) -> None:
        ctx = Ctx(requester, chat_id, card_msg)
        try:
            out = self.fleet.execute(value["uid"], int(value["gid"]),
                                     int(value["pid"]), value.get("phone", ""), bool(value.get("dry")), ctx,
                                     bool(value.get("rm")), tuple(value.get("drop") or ()))
        except Exception:  # noqa: BLE001
            log.exception("fleet add failed")
            out = Outcome(ESCALATE, "机器人内部错误，已转人工处理。", "fleet execute raised, see log")
        self._send_done(chat_id, requester, out, value.get("uid", ""))
        self._ack(out, value)
        if out.kind == ESCALATE:
            self.alerts.fault(f"⚠️ 需人工处理：{out.owner_note}\n功能：添加组织/岗位\n"
                               f"{self.lark.who(requester, chat_id)}")

    def _do_grant_pick(self, chat_id: str, card_msg: str, requester: str, value: dict) -> None:
        """A tap on the "which menu?" card: run the normal first step for that exact menu (-> the usual confirm card)."""
        ctx = Ctx(requester, chat_id, str(value.get("qid") or card_msg), private=bool(value.get("private")))
        phones = tuple(value.get("phones") or ())
        try:
            rm = bool(value.get("rm"))
            out, plan = self.grant.prepare(value.get("site", ""), "", ctx, bool(value.get("dry")), phones,
                                           picked=(int(value["st"]), int(value["mid"])), remove=rm)
            if out.kind == CONFIRM and plan:
                return self._send_card(ctx, grant_card(plan, ctx, bool(value.get("dry")) or self.cfg.grant.dry_run,
                                                       uuid.uuid4().hex, phones, rm))
        except Exception:  # noqa: BLE001
            log.exception("grant pick failed")
            out = Outcome(ESCALATE, "机器人内部错误，已转人工处理。", "grant prepare(picked) raised, see log")
        self._deliver(out, ctx, None, what="加菜单权限")

    def _do_grant_multi(self, chat_id: str, card_msg: str, requester: str, value: dict) -> None:
        """The click on the several-menus card: the usual execute for each menu in turn, one summary at the end."""
        ctx = Ctx(requester, chat_id, card_msg)
        phones = tuple(value.get("phones") or ())
        lines, last_kind = [], DONE
        menus = list(value.get("menus") or ())
        bar = Progress(self.lark, chat_id, "批量减菜单权限" if value.get("rm") else "批量加菜单权限（多个菜单）", bool(value.get("dry")))
        with self.grant.people_cache():                    # the same people for every menu: looked up once
            for n_done, (st, mid) in enumerate(menus):
                bar(n_done, 0, len(menus), "·")
                try:
                    out = self.grant.execute(None, int(st), int(mid), bool(value.get("dry")), ctx, phones, remove=bool(value.get("rm")),
                                             expect=int(value["n"]) if value.get("n") is not None else None)
                except Exception:  # noqa: BLE001
                    log.exception("grant (multi) failed")
                    out = Outcome(ESCALATE, "机器人内部错误，已转人工处理。", "grant execute raised, see log")
                info = self.grant.run_info.pop(card_msg, None)
                self._note_not_undoable(out, "menu_grant", "批量加菜单权限", requester, value,
                                        {"st": info["st"], "mid": info["mid"], "who": info["who"], "ids": info["added"]} if info else None)
                lines.append(out.text)
                if out.kind == ESCALATE:
                    self.alerts.fault(f"⚠️ 需人工处理：{out.owner_note}\n功能：批量加多个菜单权限\n{self.lark.who(requester, chat_id)}")
                if out.kind != DONE:
                    last_kind = out.kind
                if out.kind == ESCALATE:
                    break
        bar(len(lines) if last_kind == DONE else max(0, len(lines) - 1), 0 if last_kind == DONE else 1, len(menus), "")
        self.lark.send(chat_id, "text", {"text": f'<at user_id="{requester}"></at> {'减菜单权限' if value.get('rm') else '批量加菜单权限'}（{len(lines)} 个菜单）：\n\n' + "\n\n".join(lines)})
        self._ack(Outcome(last_kind, ""), value)

    def _do_grant(self, chat_id: str, card_msg: str, requester: str, value: dict) -> None:
        ctx = Ctx(requester, chat_id, card_msg)
        try:
            only = None
            if value.get("un"):
                raw = self._undo_ids.get(value["un"])
                if not raw:
                    return self.lark.send(chat_id, "text", {"text": f'<at user_id="{requester}"></at> 这张撤回卡片已失效（机器人重启过），'
                                                                    "没有做任何修改。请重新发「减权限」。"})
                only = {k: [int(x) for x in v] for k, v in json.loads(raw).items()}
            out = self.grant.execute(int(value["gid"]) if value.get("gid") is not None else None, int(value["st"]),
                                    int(value["mid"]), bool(value.get("dry")), ctx, tuple(value.get("phones") or ()),
                                    remove=bool(value.get("rm")), only=only,
                                    expect=int(value["n"]) if value.get("n") is not None else None,
                                    progress=Progress(self.lark, chat_id, "批量减菜单权限" if value.get("rm") else "批量加菜单权限", bool(value.get("dry"))))
        except Exception:  # noqa: BLE001
            log.exception("grant failed")
            out = Outcome(ESCALATE, "机器人内部错误，已转人工处理。", "grant execute raised, see log")
        info = self.grant.run_info.pop(card_msg, None)
        if info and info["remove"]:
            self._note_not_undoable(out, "menu_remove", "减菜单权限", requester, value)
        elif info:                                   # what was really added, so a bare 撤回 can take exactly that back
            self._note_not_undoable(out, "menu_grant", "批量加菜单权限", requester, value,
                                    {"st": info["st"], "mid": info["mid"], "who": info["who"], "ids": info["added"]})
        else:
            self._note_not_undoable(out, "menu_grant", "批量加菜单权限", requester, value)
        card = getattr(out, "card", None)
        sent = False
        if card:                                         # the result as a card (mention first); the text is the fallback
            card["elements"].insert(0, {"tag": "div", "text": {"tag": "lark_md", "content": f"<at id={requester}></at>"}})
            sent = self.lark.send(chat_id, "interactive", card) is not False
        if not sent:
            self.lark.send(chat_id, "text", {"text": f'<at user_id="{requester}"></at> {out.text}'})
        self._ack(out, value)
        if out.kind == ESCALATE:
            self.alerts.fault(f"⚠️ 需人工处理：{out.owner_note}\n功能：批量加菜单权限\n"
                               f"{self.lark.who(requester, chat_id)}")

    def _do_reset(self, chat_id: str, card_msg: str, requester: str, value: dict) -> None:
        ctx = Ctx(requester, chat_id, card_msg)
        out = self.reset.execute(value["kind"], value["uid"], value.get("no", ""), value.get("phone", ""), ctx,
                                 value.get("email", ""), bool(value.get("dry")))
        self._note_not_undoable(out, "reset_pwd", "重置密码", requester, value)
        mention = f'<at user_id="{requester}"></at>'
        self.lark.send(chat_id, "text", {"text": f"{mention} {out.text}"})
        if isinstance(value.get("fwd"), dict):               # the asker, in the group, hears how it went
            self._tell_asker(value["fwd"], "管理员已处理你的重置密码请求：" + out.text if out.kind in (DONE, DRY)
                             else "管理员处理你的重置密码请求时没有成功，会再联系你。")
        self._ack(out, value)
        if out.kind == ESCALATE:
            self.alerts.fault(f"⚠️ 需人工处理：{out.owner_note}\n功能：重置密码 工号 {value.get('no', '')} "
                               f"手机 {value.get('phone', '') or '-'}\n{self.lark.who(requester, chat_id)}")

    # ------------------------------------------------------------------ run
    # ------------------------------------------------------------------ groups the bot is in
    @staticmethod
    def _chat_event(data) -> tuple[str, str, str]:
        ev = data.event
        op = getattr(getattr(ev, "operator_id", None), "open_id", "") or ""
        return getattr(ev, "chat_id", "") or "", getattr(ev, "name", "") or "", op

    def _opened(self, chat_id: str, name: str, who: str) -> None:
        changed = self.cfg.auto_open_groups and self.chats.add(chat_id, name)
        self.audit.log(feature="chat_whitelist", event="added" if changed else "added_ignored", requester=who,
                       chat_id=chat_id, detail=name)
        log.info("bot added to group %s (%s): whitelisted=%s", chat_id, name, bool(changed))
        if changed:
            self.lark.dm_owner(f"✅ 已加入群「{name or chat_id}」，已自动开放：群里任何人可 @ 我使用 "
                               f"{'、'.join(self.cfg.open_features)}，其余功能仍只有管理员能用。（chat_id：{chat_id}）")

    def _closed(self, chat_id: str, why: str, who: str = "") -> None:
        changed = self.chats.remove(chat_id)
        self.audit.log(feature="chat_whitelist", event="removed" if changed else "removed_noop", requester=who,
                       chat_id=chat_id, detail=why)
        log.info("bot left group %s (%s): removed from whitelist=%s", chat_id, why, changed)
        if changed and self.cfg.auto_open_groups:
            self.lark.dm_owner(f"🗑️ {why}，已从白名单删除。（chat_id：{chat_id}）")

    def on_chat_added(self, data) -> None:
        chat_id, name, who = self._chat_event(data)
        self._opened(chat_id, name, who)

    def on_chat_removed(self, data) -> None:
        chat_id, name, who = self._chat_event(data)
        self._closed(chat_id, f"已被移出群「{name or chat_id}」", who)

    def on_chat_disbanded(self, data) -> None:
        chat_id, name, who = self._chat_event(data)
        self._closed(chat_id, f"群「{name or chat_id}」已解散", who)

    def reconcile_chats(self) -> None:
        """At start-up: the registry must match the groups the bot is really in (it may have been added or removed
        while it was offline). Never raises: on a failure the last known registry stays."""
        if not self.cfg.auto_open_groups:
            return
        try:
            groups = self.lark.group_chats()
        except Exception:  # noqa: BLE001
            log.exception("could not list the groups the bot is in; keeping the last known list")
            return
        added, removed = self.chats.reconcile(groups)
        log.info("groups the bot is in: %d (opened %d, closed %d)", len(groups), len(added), len(removed))
        for c in added:
            self.audit.log(feature="chat_whitelist", event="added_startup", requester="", chat_id=c, detail=groups.get(c, ""))
        for c in removed:
            self.audit.log(feature="chat_whitelist", event="removed_startup", requester="", chat_id=c)
        if added or removed:
            names = "、".join(f"「{groups.get(c) or c}」" for c in sorted(added))
            self.lark.dm_owner(f"启动时核对了机器人所在的群：新开放 {len(added)} 个{('：' + names) if names else ''}，"
                               f"移除 {len(removed)} 个。群里任何人可 @ 我使用 {'、'.join(self.cfg.open_features)}。")

    KEEPALIVE_RETRY_S = 60            # after a network blip ping again soon, instead of going quiet for a whole interval
    KEEPALIVE_NET_ALERT_AFTER = 3     # ... and only bother the owner when it lasts this many tries in a row

    def keepalive_step(self, fails: int = 0) -> tuple[int, float]:
        """One keepalive ping -> (consecutive network failures, seconds until the next ping).
        A DNS / connection blip is not a login problem: retry in a minute, alert only if it keeps failing, and say it is
        the network. Only a real login failure (after the plugin's own re-login) alerts at once and backs off for an hour."""
        interval = self.cfg.dms_keepalive_s
        try:
            self.dms.keepalive()
        except (httpx.TransportError, OSError) as e:
            fails += 1
            log.warning("keepalive failed (network, try %d): %s", fails, e)
            if fails == self.KEEPALIVE_NET_ALERT_AFTER:
                self.alerts.fault(f"⚠️ 服务器连不上 DMS（网络 / DNS，已连续 {fails} 次）：{e}\n"
                                  "这不是登录失效；网络恢复后保活会自动继续，不用重新拿 token。")
            return fails, min(self.KEEPALIVE_RETRY_S, interval)
        except Exception as e:  # noqa: BLE001
            log.warning("keepalive failed: %s", e)
            self.alerts.fault(f"⚠️ DMS keepalive 失败（可能登录已失效）：{e}\n{TOKEN_HELP}")
            return 0, 3600                    # don't spam the owner
        if fails:
            log.info("keepalive recovered after %d failed tries", fails)
        return 0, interval

    def keepalive_loop(self) -> None:
        stop, fails, wait = threading.Event(), 0, self.cfg.dms_keepalive_s
        while not stop.wait(wait):
            fails, wait = self.keepalive_step(fails)

    def alerts_loop(self) -> None:
        """Merged fault notices and the hourly digest of no-result replies (see app/alerts.py)."""
        while True:
            time.sleep(30)
            try:
                self.alerts.tick()
            except Exception:  # noqa: BLE001 - this thread must never die
                log.exception("alerts tick failed")
            try:
                self._heartbeat_if_due()
            except Exception:  # noqa: BLE001
                log.exception("heartbeat failed")

    def _heartbeat_text(self) -> str:
        ev, lost = self.audit.counts_since(24)
        n = lambda *k: sum(ev.get(x, 0) for x in k)   # noqa: E731
        c = self.alerts.counters
        faults = n("escalate", "dms_error", "auth_error", "error", "verify_failed")
        lines = [f"💚 DMS 机器人日报（美东 {fmt(now_utc(), abbr=False)[5:16]}）：运行正常",
                 f"版本：{self.version or '未知'}",
                 f"过去 24 小时：写入成功 {n('ok')}｜试运行 {n('dry_run')}｜无需修改 {n('noop')}｜没查到 {n('not_found')}｜"
                 f"取消 {n('cancelled')}｜查询 {n('queried')}",
                 f"出错 {faults} 次（审计记录）｜故障提醒 {c.get('faults', 0)} 条｜没有结果的回复 {c.get('notes', 0)} 条"]
        if lost:
            lines.append(f"⚠️ 有 {lost} 次写入开始了但没有结果记录（可能被重启打断），请到 DMS 核对。")
        lines.append("每天这个时间都会收到这条；哪天没收到，说明机器人或私聊通道有问题，请登录服务器看 bot.log。")
        self.alerts.counters.clear()
        return "\n".join(lines)

    def _heartbeat_if_due(self) -> None:
        h = self.cfg.heartbeat_hour
        if h < 0:
            return
        now = now_utc().astimezone(ET)
        day = now.strftime("%Y-%m-%d")
        if now.hour < h or getattr(self, "_hb_day", None) == day:
            return
        self._hb_day = day
        self.lark.dm_owner(self._heartbeat_text())

    def _arm_heartbeat(self) -> None:
        """A start after today's heartbeat hour must not send it again at once (the start-up DM just went out)."""
        now = now_utc().astimezone(ET)
        if self.cfg.heartbeat_hour >= 0 and now.hour >= self.cfg.heartbeat_hour:
            self._hb_day = now.strftime("%Y-%m-%d")

    def _announce_start(self) -> None:
        """A DM to the owner each time the bot starts: proves the DM channel works and says which code and which switches
        are live (a pull without a restart, or a feature still in dry-run, is otherwise invisible)."""
        def state(name: str, label: str, dry: bool = True) -> str:
            f = getattr(self.cfg, name, None)
            if f is None or not getattr(f, "enabled", False):
                return f"{label} 关"
            return f"{label} 开" if not dry or not getattr(f, "dry_run", False) else f"{label} 试运行"
        c = self.cfg
        feats = "｜".join([state("query", "查询", dry=False), state("fleet", "岗位/车队/多人派送/撤回"), state("status", "在职状态"),
                            state("grant", "菜单权限"), state("reset", "重置密码"), state("create", "创建账号/外部员工"),
                            state("change_phone", "改手机号")])
        try:
            self.lark.dm_owner(f"✅ DMS 机器人已启动\n版本：{self.version or '未知'}\n时间：{fmt(now_utc())}\n"
                               f"功能（试运行 = 只预览不写入）：{feats}\n"
                               f"群里任何人可用：{', '.join(c.open_features) if c.auto_open_groups else '（未开放，只有白名单）'}\n"
                               f"故障合并 {c.alert_window_s // 60} 分钟｜没有结果的回复汇总：{'每 %d 分钟' % (c.alert_digest_s // 60) if c.alert_digest_s else '关'}｜"
                               f"每日日报：{'美东每天 %d 点' % c.heartbeat_hour if c.heartbeat_hour >= 0 else '关'}")
        except Exception:  # noqa: BLE001 - a failed notice must never keep the bot from starting
            log.exception("could not send the start-up message")

    def run(self) -> None:
        self._publish_busy()                               # nothing is running yet (a file left by a killed bot would block updates)
        self._announce_start()
        self._arm_heartbeat()
        threading.Thread(target=self.alerts_loop, daemon=True).start()
        if self.cfg.dms_keepalive_s > 0:
            threading.Thread(target=self.keepalive_loop, daemon=True).start()
        self.reconcile_chats()
        handler = (lark.EventDispatcherHandler.builder("", "")
                   .register_p2_im_message_receive_v1(self.on_message)
                   .register_p2_card_action_trigger(self.on_card)
                   .register_p2_im_chat_member_bot_added_v1(self.on_chat_added)
                   .register_p2_im_chat_member_bot_deleted_v1(self.on_chat_removed)
                   .register_p2_im_chat_disbanded_v1(self.on_chat_disbanded)
                   # subscribed in the Lark console but of no use to us: swallow them instead of logging "processor not found"
                   .register_p2_im_message_message_read_v1(lambda _d: None)
                   .register_p2_im_message_reaction_created_v1(lambda _d: None)
                   .register_p2_im_message_reaction_deleted_v1(lambda _d: None).build())
        ws = lark.ws.Client(self.cfg.lark_app_id, self.cfg.lark_app_secret, event_handler=handler,
                            domain=self.lark.domain, log_level=lark.LogLevel.INFO)
        ws.start()
