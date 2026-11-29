"""Lark bot: long-connection event handling and the reset flow.

Flow:
  @bot 重置 <手机号>
    -> access check + rate limit
    -> DMS search by phone
    -> confirmation card (masked info) per match
    -> requester clicks confirm (only the requester may)
    -> email looked up from the *clicker's* Lark profile, never from message text
    -> DMS resetPwd + sendUserPwd, result posted to chat, audit logged
"""
from __future__ import annotations

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor

import lark_oapi as lark
from lark_oapi.api.contact.v3 import GetUserRequest
from lark_oapi.api.im.v1 import (CreateMessageRequest, CreateMessageRequestBody,
                                 ReplyMessageRequest, ReplyMessageRequestBody)
from lark_oapi.event.callback.model.p2_card_action_trigger import (
    P2CardActionTrigger, P2CardActionTriggerResponse)

from .config import Config
from .dms import DmsClient, DmsError, DmsRateLimited, Staff
from .provision import (DEFAULT_POST, PDA_TAB, PERMISSIONS, REGION_TEAM, is_provision_request, parse_request,
                        provision_card, resolve_menus)
from .security import (Audit, RateLimiter, check_access, email_allowed, extract_phone,
                       mask_email, mask_phone)

log = logging.getLogger(__name__)

HELP = ("用法：@我 重置 <手机号>，例如：@我 重置 2562778382\n"
        "开临时工/虚拟号：@我 帮忙开一个DEN01的虚拟号，功能需要站点签入、签到签退…")


class ResetBot:
    def __init__(self, cfg: Config, dms: DmsClient, audit: Audit):
        self.cfg, self.dms, self.audit = cfg, dms, audit
        self.limiter = RateLimiter(cfg.rate_limit_count, cfg.rate_limit_window_s)
        # LARK_DOMAIN: "feishu" | "lark" | a full base URL (e.g. https://open.larkenterprise.com)
        d = cfg.lark_domain
        self.domain = (d if d.startswith("http") else
                       lark.FEISHU_DOMAIN if d.lower() == "feishu" else lark.LARK_DOMAIN)
        self.client = (lark.Client.builder().app_id(cfg.lark_app_id)
                       .app_secret(cfg.lark_app_secret).domain(self.domain).build())
        self._pool = ThreadPoolExecutor(max_workers=4)
        self._done: set[str] = set()          # (message_id:uid) already executed -> no double click
        self._done_lock = threading.Lock()

    # ------------------------------------------------------------------ Lark helpers
    def _reply(self, message_id: str, text: str) -> None:
        req = (ReplyMessageRequest.builder().message_id(message_id)
               .request_body(ReplyMessageRequestBody.builder()
                             .msg_type("text").content(json.dumps({"text": text})).build()).build())
        resp = self.client.im.v1.message.reply(req)
        if not resp.success():
            log.error("reply failed: %s %s", resp.code, resp.msg)

    def _send_chat(self, chat_id: str, msg_type: str, content: dict) -> None:
        req = (CreateMessageRequest.builder().receive_id_type("chat_id")
               .request_body(CreateMessageRequestBody.builder().receive_id(chat_id)
                             .msg_type(msg_type).content(json.dumps(content)).build()).build())
        resp = self.client.im.v1.message.create(req)
        if not resp.success():
            log.error("send failed: %s %s", resp.code, resp.msg)

    def _get_email(self, open_id: str) -> str | None:
        """Needs contact scope for user email; prefers the enterprise mailbox."""
        req = GetUserRequest.builder().user_id(open_id).user_id_type("open_id").build()
        resp = self.client.contact.v3.user.get(req)
        if not resp.success() or not resp.data or not resp.data.user:
            log.error("get user failed: %s %s", resp.code, resp.msg)
            return None
        u = resp.data.user
        return getattr(u, "enterprise_email", None) or getattr(u, "email", None)

    # ------------------------------------------------------------------ message event
    def on_message(self, data) -> None:
        msg = data.event.message
        open_id = data.event.sender.sender_id.open_id
        if msg.message_type != "text":
            return
        # In groups only react when the bot is @-mentioned (Lark already filters by scope,
        # but be explicit for p2p chats / other scopes).
        if msg.chat_type == "group" and not msg.mentions:
            return
        self._pool.submit(self._handle_message, msg.chat_id, msg.message_id, open_id,
                          json.loads(msg.content).get("text", ""))

    def _handle_message(self, chat_id: str, message_id: str, open_id: str, text: str) -> None:
        try:
            denied = check_access(self.cfg, chat_id, open_id)
            if denied:
                self.audit.log(requester=open_id, chat_id=chat_id, event="denied", detail=denied)
                return self._reply(message_id, denied)

            phone = extract_phone(text)
            if is_provision_request(text):
                req = parse_request(text, phone)
                return self._send_chat(chat_id, "interactive", provision_card(req, open_id))
            if not phone:
                return self._reply(message_id, HELP)

            if not self.limiter.allow(open_id):
                self.audit.log(requester=open_id, chat_id=chat_id, event="local_rate_limited",
                               phone=phone)
                return self._reply(message_id, "操作过于频繁，请稍后再试。")

            staff = self.dms.search_by_phone(phone)
            self.audit.log(requester=open_id, chat_id=chat_id, event="search", phone=phone,
                           detail=f"{len(staff)} result(s)")
            if not staff:
                return self._reply(message_id, f"未找到手机号 {mask_phone(phone)} 对应的外部员工。")
            for s in staff[:5]:
                self._send_chat(chat_id, "interactive", self._confirm_card(s, open_id, phone))
        except DmsError as e:
            log.exception("DMS error")
            self.audit.log(requester=open_id, chat_id=chat_id, event="search_error", detail=str(e))
            self._reply(message_id, "DMS 查询失败，请稍后再试或联系管理员。")
        except Exception:
            log.exception("unhandled error")
            self._reply(message_id, "机器人内部错误，请联系管理员。")

    # ------------------------------------------------------------------ cards
    @staticmethod
    def _confirm_card(s: Staff, requester: str, phone: str) -> dict:
        active = s.status == "0"
        body = (f"**姓名**：{s.name_masked}\n**工号**：{s.user_no}\n**手机**：{s.phone_masked}\n"
                f"**站点/分组**：{s.group_names}\n**岗位**：{s.post_name}\n"
                f"**状态**：{'在职' if active else '非在职（status=' + s.status + '）'}\n\n"
                "确认后将重置该员工密码，并把新密码发送到**你本人**的企业邮箱。")
        elements: list[dict] = [{"tag": "div", "text": {"tag": "lark_md", "content": body}}]
        if active:
            elements.append({"tag": "action", "actions": [{
                "tag": "button", "type": "danger",
                "text": {"tag": "plain_text", "content": "确认重置并发送到我的邮箱"},
                "value": {"act": "reset", "uid": s.user_id_str, "no": s.user_no,
                          "requester": requester, "phone": phone}}]})
        return {"config": {"wide_screen_mode": True},
                "header": {"title": {"tag": "plain_text", "content": "重置外部员工密码"},
                           "template": "orange"},
                "elements": elements}

    # ------------------------------------------------------------------ card callback
    def on_card(self, data: P2CardActionTrigger) -> P2CardActionTriggerResponse:
        ev = data.event
        value = ev.action.value or {}
        clicker = ev.operator.open_id
        chat_id = ev.context.open_chat_id
        message_id = ev.context.open_message_id

        def toast(kind: str, text: str) -> P2CardActionTriggerResponse:
            return P2CardActionTriggerResponse({"toast": {"type": kind, "content": text}})

        if value.get("act") not in ("reset", "provision"):
            return toast("error", "未知操作")
        if clicker != value.get("requester"):
            return toast("error", "只有发起人本人可以确认。")
        denied = check_access(self.cfg, chat_id, clicker)
        if denied:
            return toast("error", denied)

        if value["act"] == "provision":
            form = dict(getattr(ev.action, "form_value", None) or {})
            if not (form.get("name") and form.get("phone") and form.get("station") and form.get("perms")):
                return toast("error", "请填写完整：姓名、手机号、组织、权限。")
            if not self.limiter.allow(clicker):
                return toast("error", "操作过于频繁，请稍后再试。")
            key = f"{message_id}:provision"
            with self._done_lock:
                if key in self._done:
                    return toast("info", "已处理过，请勿重复提交。")
                self._done.add(key)
            self._pool.submit(self._do_provision, chat_id, clicker, form)
            return toast("info", "处理中，结果稍后在群里通知。")

        key = f"{message_id}:{value['uid']}"
        with self._done_lock:
            if key in self._done:
                return toast("info", "已处理过，请勿重复点击。")
            self._done.add(key)

        # Card callbacks must answer within ~3s: do the work in the background.
        self._pool.submit(self._do_reset, chat_id, clicker, value)
        return toast("info", "处理中，结果稍后在群里通知。")

    def _do_reset(self, chat_id: str, requester: str, value: dict) -> None:
        phone, user_no, uid = value.get("phone", ""), value.get("no", ""), value["uid"]
        mention = f'<at user_id="{requester}"></at>'
        email = ""
        try:
            email = self._get_email(requester) or ""
            if not email:
                self.audit.log(requester=requester, chat_id=chat_id, event="no_email",
                               phone=phone, target_user_no=user_no)
                return self._send_chat(chat_id, "text", {"text": f"{mention} 读取不到你的邮箱，无法发送。请联系管理员。"})
            if not email_allowed(self.cfg, email):
                self.audit.log(requester=requester, chat_id=chat_id, event="email_domain_denied",
                               email=email, phone=phone, target_user_no=user_no)
                return self._send_chat(chat_id, "text", {"text": f"{mention} 你的邮箱域名不在允许范围内。"})

            self.dms.reset_and_send(uid, email)
            self.audit.log(requester=requester, chat_id=chat_id, event="reset_ok", email=email,
                           phone=phone, target_user_no=user_no)
            self._send_chat(chat_id, "text", {"text": f"{mention} 工号 {user_no} 的密码已重置，新密码已发送到 {mask_email(email)}。"})
        except DmsRateLimited:
            self.audit.log(requester=requester, chat_id=chat_id, event="dms_rate_limited",
                           email=email, phone=phone, target_user_no=user_no)
            self._send_chat(chat_id, "text", {"text": f"{mention} DMS 提示请求过于频繁，请稍后再试。"})
        except Exception as e:
            log.exception("reset failed")
            self.audit.log(requester=requester, chat_id=chat_id, event="reset_error",
                           email=email, phone=phone, target_user_no=user_no, detail=str(e))
            self._send_chat(chat_id, "text", {"text": f"{mention} 重置失败，请联系管理员（不要重复点击）。"})

    def _do_provision(self, chat_id: str, requester: str, form: dict) -> None:
        name, station = str(form["name"]).strip(), str(form["station"]).strip()
        dept_name = str(form.get("dept") or "").strip()
        phone = "".join(c for c in str(form["phone"]) if c.isdigit())
        perms = [p for p in form["perms"] if p in PERMISSIONS]
        mention = f'<at user_id="{requester}"></at>'
        email = ""

        def say(text: str) -> None:
            self._send_chat(chat_id, "text", {"text": f"{mention} {text}"})
        try:
            email = self._get_email(requester) or ""
            if not email:
                return say("读取不到你的邮箱，无法创建。请联系管理员。")
            if not email_allowed(self.cfg, email):
                return say("你的邮箱域名不在允许范围内。")
            if not 7 <= len(phone) <= 15 or not perms:
                return say("手机号或权限无效，请重新发起。")

            grp = self.dms.find_group(station)
            if not grp:
                return say(f"DMS 里找不到站点「{station}」，请核对后重新发起。")
            group_id, region = grp
            dept_name = dept_name or REGION_TEAM.get(region, "")
            dept_id = self.dms.find_dept_id(dept_name) if dept_name else None
            if dept_id is None:
                return say(f"站点 {station}（{region}）找不到对应的所属组织，请在表单「所属组织」里手动填写部门名称。")
            post_id = self.dms.find_post_id(group_id, DEFAULT_POST)
            if post_id is None:
                return say(f"站点 {station} 下没有岗位「{DEFAULT_POST}」，请联系管理员。")
            if self.dms.find_internal_by_phone(phone):
                self.audit.log(requester=requester, chat_id=chat_id, event="provision_dup", phone=phone)
                return say(f"手机号 {mask_phone(phone)} 已存在账号，未重复创建。")

            uid = self.dms.create_temp_worker(user_no=self.dms.next_user_no(), name=name, phone=phone,
                                              dept_id=dept_id, group_id=group_id, post_id=post_id)
            self.audit.log(requester=requester, chat_id=chat_id, event="provision_created",
                           email=email, phone=phone, detail=f"station={station} dept={dept_name} perms={perms}")
            # Re-search by phone (as the UI flow does) to get the numeric user id.
            matches = [m for m in self.dms.find_internal_by_phone(phone) if m.user_id_str == uid] \
                or self.dms.find_internal_by_phone(phone)
            if len(matches) != 1:
                return say(f"账号已创建，但按手机号检索到 {len(matches)} 条，未分配权限，请人工处理。")
            staff = matches[0]

            system_type = self.dms.system_type(PDA_TAB)
            if system_type is None:
                return say(f"账号已创建（工号 {staff.user_no}），但找不到菜单系统「{PDA_TAB}」，未分配权限，请人工处理。")
            entries, missing = resolve_menus(self.dms.get_menu_tree(system_type), perms,
                                             staff.user_id, system_type)
            if missing:
                self.audit.log(requester=requester, chat_id=chat_id, event="provision_menu_missing",
                               phone=phone, detail=",".join(missing))
                return say(f"账号已创建（工号 {staff.user_no}），但{PDA_TAB}菜单里找不到：{'、'.join(missing)}。"
                           "未分配任何权限，请人工处理。")
            self.dms.bind_menus(staff.user_id_str, entries)
            self.dms.send_pwd(staff.user_id_str, email)      # initial password -> requester's mailbox
            self.audit.log(requester=requester, chat_id=chat_id, event="provision_ok", email=email,
                           phone=phone, target_user_no=staff.user_no, detail=f"perms={perms}")
            say(f"已创建临时工 {name}（工号 {staff.user_no}，站点 {station}，{mask_phone(phone)}），"
                f"已分配{PDA_TAB}权限：{'、'.join(perms)}。初始密码已发送到 {mask_email(email)}。")
        except DmsRateLimited:
            say("DMS 提示请求过于频繁，请稍后再试。")
        except Exception as e:
            log.exception("provision failed")
            self.audit.log(requester=requester, chat_id=chat_id, event="provision_error",
                           email=email, phone=phone, detail=str(e))
            say("创建失败，请联系管理员（不要重复提交，可能已部分创建）。")

    # ------------------------------------------------------------------ run
    def run(self) -> None:
        handler = (lark.EventDispatcherHandler.builder("", "")
                   .register_p2_im_message_receive_v1(self.on_message)
                   .register_p2_card_action_trigger(self.on_card).build())
        ws = lark.ws.Client(self.cfg.lark_app_id, self.cfg.lark_app_secret,
                            event_handler=handler, domain=self.domain,
                            log_level=lark.LogLevel.INFO)
        ws.start()
