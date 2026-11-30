import json

import httpx

from app.core.dms import DmsClient, StaticTokenProvider

DETAIL = {"userId": 1, "userMold": "0", "userNo": "1", "userName": "A B", "phoneNumber": "7725550001",
          "depts": [], "groups": [83, 1420], "email": "", "status": "0", "datetimeFormat": None,
          "country": "US", "jobNumber": "1", "source": 0, "checkPhone": 1, "checkPhoneName": "已验证",
          "areaCode": "+1", "isMultiDelivery": 0, "roles": None,
          "baseUserGroupsInfoVOS": [{"groupId": 83, "postList": [115], "sort": 1},
                                    {"groupId": 1420, "postList": [115], "sort": 2}]}


class FakeDms:
    """Stateful fake of the external-staff DMS endpoints (shapes from a real HAR)."""

    def __init__(self, records=1, status="0", update_works=True, phone="7725550001", internal=None,
                 update_mode="ok", detail_fails_after_update=False):
        # update_mode: ok | fail (500, nothing applied) | lands_then_fail (applied, but the response is a 500)
        # internal: list of dicts {jobNumber, userIdStr, status, email, phone}
        self.internal = internal or []
        self.detail = dict(DETAIL, status=status, phoneNumber=phone)
        self.records, self.update_works = records, update_works
        self.update_mode, self.detail_fails_after_update = update_mode, detail_fails_after_update
        self.updates, self.resets, self.sends, self.calls = [], [], [], 0

    def handler(self, req: httpx.Request):
        self.calls += 1
        path = req.url.path
        if path.endswith("/externalStaffUserPage/desensitize"):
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
            if self.detail_fails_after_update and self.updates:
                return httpx.Response(500, json={})
            return httpx.Response(200, json={"code": 200, "data": self.detail})
        if path.endswith("/externalStaffUserUpdate"):
            body = json.loads(req.content)
            self.updates.append(body)
            if self.update_mode == "fail":
                return httpx.Response(500, json={})
            if self.update_works:
                self.detail["status"] = body["status"]
            if self.update_mode == "lands_then_fail":
                return httpx.Response(500, json={})
            return httpx.Response(200, json={"code": 200, "data": True})
        if "/resetPwd/" in path:
            self.resets.append(path.rsplit("/", 1)[-1])
            return httpx.Response(200, json={"code": 200, "data": None})
        if path.endswith("/sendUserPwd"):
            self.sends.append(json.loads(req.content))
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

    def reply(self, message_id, text): self.replies.append(text)
    def react(self, message_id): self.reactions.append(message_id)
    def send(self, receive_id, msg_type, content, id_type="chat_id"): self.sent.append((msg_type, content))
    def dm_owner(self, text): self.owner.append(text)
    def employee_no(self, open_id): return self._eno
    def profile_email(self, open_id): return None
    def who(self, open_id, chat_id): return f"发起人：{open_id}\n来自：{chat_id}"
