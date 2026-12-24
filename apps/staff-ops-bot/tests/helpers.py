import json

import httpx

from app.core.dms import DmsClient, StaticTokenProvider

DETAIL = {"userId": 1, "userMold": "0", "userNo": "1", "userName": "A B", "phoneNumber": "7725550001",
          "depts": [], "groups": [83, 1420], "email": "", "status": "0", "datetimeFormat": None,
          "country": "US", "jobNumber": "1", "source": 0, "checkPhone": 1, "checkPhoneName": "已验证",
          "areaCode": "+1", "isMultiDelivery": 0, "roles": None,
          "baseUserGroupsInfoVOS": [{"groupId": 83, "postList": [115], "sort": 1},
                                    {"groupId": 1420, "postList": [115], "sort": 2}]}


def task_endpoints(fake, req: httpx.Request):
    """The 派送任务 list / waybill endpoints: fake.task_rows (list of task dicts), fake.task_waybills ({taskId: [rows]}),
    fake.tasks_fail (a 500 from DMS). Returns None for any other path."""
    path = req.url.path
    if path.endswith("/hubAssignTask/pageList"):
        if getattr(fake, "tasks_fail", False):
            return httpx.Response(500)
        rows = getattr(fake, "task_rows", [])
        return httpx.Response(200, json={"code": 200, "rows": rows, "total": len(rows)})
    if path.endswith("/findWaybillPageList"):
        rows = getattr(fake, "task_waybills", {}).get(int(req.url.params["taskId"]), [])
        return httpx.Response(200, json={"code": 200, "rows": rows, "total": len(rows)})
    return None


class FakeDms:
    """Stateful fake of the external-staff DMS endpoints (shapes from a real HAR)."""

    def __init__(self, records=1, status="0", update_works=True, phone="7725550001", internal=None,
                 extra_external=None):
        # internal: list of dicts {jobNumber, userIdStr, status, email, phone}
        # extra_external: list of dicts {userIdStr, userNo, phone, status} returned by a phone
        #                 search that doesn't match `phone` (e.g. a duplicate-number check)
        self.internal = internal or []
        self.extra_external = extra_external or []
        self.detail = dict(DETAIL, status=status, phoneNumber=phone)
        self.records, self.update_works = records, update_works
        self.updates, self.resets, self.sends, self.calls = [], [], [], 0
        self.sms_captchas, self.phone_updates = [], []
        self.multi_by_user: dict = {}

    def handler(self, req: httpx.Request):
        self.calls += 1
        path = req.url.path
        got = task_endpoints(self, req)
        if got is not None:
            return got
        if path.endswith("/externalStaffUserPage/desensitize"):
            body = json.loads(req.content)
            wanted = body.get("phoneNumber", "")
            extra = [e for e in self.extra_external if not wanted or e["phone"] == wanted]
            if extra:
                recs = [{"userIdStr": e["userIdStr"], "userNo": e["userNo"], "userName": "*** Lee",
                         "phoneNumber": e["phone"][:3] + "***" + e["phone"][-4:],
                         "groupNames": "G", "postName": "Driver", "status": e.get("status", "0")}
                        for e in extra]
                return httpx.Response(200, json={"code": 200, "data": {"records": recs}})
            recs = [{"userIdStr": f"E{i}", "userNo": "1", "userName": "*** Hill", "phoneNumber": "772***0001",
                     "groupNames": "G", "postName": "Driver", "status": self.detail["status"]}
                    for i in range(self.records)]
            return httpx.Response(200, json={"code": 200, "data": {"records": recs}})
        if path.endswith("/internalStaffUserPage/desensitize"):
            body = json.loads(req.content)
            assert body["userType"] == "00"
            recs = [{"userIdStr": i["userIdStr"], "userNo": "9", "userName": "*** Lee", "jobNumber": i["jobNumber"],
                     "groupNames": "HQ", "postName": "IT", "status": i["status"]}
                    for i in self.internal
                    if (not body["jobNumber"] or body["jobNumber"] in i["jobNumber"])        # fuzzy like DMS
                    and (not body["phoneNumber"] or body["phoneNumber"] == i["phone"])]
            return httpx.Response(200, json={"code": 200, "data": {"records": recs}})
        if path.endswith("/getUserDetail"):
            uid = json.loads(req.content)["userIdStr"]
            for i in self.internal:
                if i["userIdStr"] == uid:
                    return httpx.Response(200, json={"code": 200, "data": dict(
                        DETAIL, userId=9, userNo="9", status=i["status"], email=i["email"], phoneNumber=i["phone"])})
            for e in self.extra_external:
                if e["userIdStr"] == uid:
                    return httpx.Response(200, json={"code": 200, "data": dict(
                        DETAIL, userId=e["userNo"], userNo=e["userNo"], status=e.get("status", "0"),
                        phoneNumber=e["phone"], isMultiDelivery=self.multi_by_user.get(e["userNo"], 0))})
            return httpx.Response(200, json={"code": 200, "data": self.detail})
        if path.endswith("/externalStaffUserUpdate"):
            body = json.loads(req.content)
            self.updates.append(body)
            if self.update_works:
                self.multi_by_user[body.get("userId")] = body.get("isMultiDelivery", 0)      # per extra_external driver
                self.detail["status"] = body["status"]
                self.detail["isMultiDelivery"] = body.get("isMultiDelivery", 0)
                if "phoneCaptcha" in body:
                    self.phone_updates.append(body)
                    self.detail["phoneNumber"] = body["phoneNumber"]
            return httpx.Response(200, json={"code": 200, "data": True})
        if "/resetPwd/" in path:
            self.resets.append(path.rsplit("/", 1)[-1])
            return httpx.Response(200, json={"code": 200, "data": None})
        if path.endswith("/sendUserPwd"):
            self.sends.append(json.loads(req.content))
            return httpx.Response(200, json={"code": 200, "data": None})
        if path.endswith("/sms/sendSmsCaptcha"):
            self.sms_captchas.append(json.loads(req.content))
            return httpx.Response(200, json={"code": 200, "data": None})
        return httpx.Response(404)

    def client(self) -> DmsClient:
        return DmsClient("https://x/prod-api", "tag", StaticTokenProvider("t"),
                         transport=httpx.MockTransport(self.handler))


class FakeLark:
    """Records what the bot would send to Lark."""

    def __init__(self, employee_no="E100"):
        self.replies, self.reactions, self.sent, self.owner, self._eno = [], [], [], [], employee_no
        self.domain = None
        self.recalled, self.recall_fails = [], set()
        self.owner_cards = []

    def reply(self, message_id, text, track=True):
        from app.core.lark import SILENT                 # the real client drops replies to messages picked up without an @
        if not SILENT.get():
            self.replies.append(text)
    def recall(self, message_id):
        if message_id in self.recall_fails:
            return False
        self.recalled.append(message_id)
        entry = getattr(self, "_by_id", {}).get(message_id)
        if entry is not None:                           # a card the bot sent with send_card_id disappears from the chat
            self.sent[:] = [x for x in self.sent if x is not entry]
        return True
    def react(self, message_id, emoji=""):
        self.reactions.append(message_id)
        self.reaction_emojis = getattr(self, "reaction_emojis", []) + [emoji or "DONE"]
    def send_card_id(self, chat_id, card):
        entry = ("interactive", card)
        self.sent.append(entry)
        self.card_ids = getattr(self, "card_ids", []) + [f"pm_{len(self.sent)}"]
        self.__dict__.setdefault("_by_id", {})[self.card_ids[-1]] = entry
        return self.card_ids[-1]

    def update_card(self, message_id, card):
        self.updates = getattr(self, "updates", []) + [(message_id, card)]
        return True

    def send(self, receive_id, msg_type, content, id_type="chat_id", reply_to=""):
        if id_type == "open_id":                      # a DM to a person (the owner): kept apart from chat messages
            self.owner.append(json.dumps(content, ensure_ascii=False))
            self.owner_cards.append(content) if msg_type == "interactive" else None
            return
        self.sent.append((msg_type, content))
    def dm_owner(self, text): self.owner.append(text)
    def bot_open_id(self): return "ou_bot"
    def group_chats(self): return dict(getattr(self, "_groups", {}))
    def chat_member_ids(self, chat_id):
        got = getattr(self, "_members", {}).get(chat_id)
        if got is None:
            raise RuntimeError("no access")
        return set(got)
    def employee_no(self, open_id): return self._eno
    def profile_email(self, open_id): return None
    def who(self, open_id, chat_id): return f"发起人：{open_id}\n来自：{chat_id}"


def sent_text(msg) -> str:
    """Text of a message the bot sent: a plain text, or the body of a result card (the 撤回 button card)."""
    content = msg[1]
    if "text" in content:
        return content["text"]
    return "\n".join(e["text"]["content"] for e in content["elements"] if e.get("tag") == "div")
