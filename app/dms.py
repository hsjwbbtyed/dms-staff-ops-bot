"""DMS client: search an external staff member by phone, reset password, send it by email.

Endpoints (taken from a browser HAR capture):
  POST /bas-baseapi/pc/user-info/externalStaffUserPage/desensitize   search
  GET  /bas-baseapi/pc/user-info/resetPwd/{userIdStr}                reset
  POST /bas-baseapi/pc/user-info/sendUserPwd                         email the new password
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Protocol

import httpx

log = logging.getLogger(__name__)

CODE_OK = 200
CODE_RATE_LIMITED = 1100020      # "请求频繁"
CODE_UNAUTHORIZED = 401


class DmsError(Exception):
    def __init__(self, code: int | None, msg: str = ""):
        super().__init__(f"DMS error code={code} msg={msg}")
        self.code, self.msg = code, msg


class DmsRateLimited(DmsError):
    pass


class DmsAuthError(DmsError):
    pass


@dataclass(frozen=True)
class Staff:
    user_id_str: str      # encrypted id, required by reset/send
    user_no: str
    name_masked: str
    phone_masked: str
    group_names: str
    post_name: str
    status: str           # "0" = active (在职)
    user_id: int = 0      # numeric id (needed by userBindMenu)
    user_mold: str = ""   # "1" = 临时工


class TokenProvider(Protocol):
    def get(self) -> str: ...
    def refresh(self) -> str: ...


class StaticTokenProvider:
    """Dev only: a bearer token copied from a browser session. It expires, so replace it
    with a real login-based provider once the service account is available."""

    def __init__(self, token: str):
        self._token = token

    def get(self) -> str:
        return self._token

    def refresh(self) -> str:
        raise DmsAuthError(CODE_UNAUTHORIZED, "token expired; implement LoginTokenProvider")


class LoginTokenProvider:
    """TODO: POST /bas-baseapi/pc/login with {username, password, code, uuid, browserFingerprint}.
    The password is encrypted client-side by DMS's frontend JS, so the algorithm must be
    confirmed with the DMS team (or captured from the login bundle) before implementing."""

    def __init__(self, username: str, password: str):
        self.username, self.password = username, password

    def get(self) -> str:
        raise NotImplementedError("login flow not implemented yet")

    refresh = get


class DmsClient:
    def __init__(self, base_url: str, auth_tag: str, tokens: TokenProvider,
                 user_type: str = "01", transport: httpx.BaseTransport | None = None):
        self._tokens = tokens
        self._user_type = user_type
        self._http = httpx.Client(base_url=base_url, timeout=15, transport=transport,
                                  headers={"auth-tag-x": auth_tag, "lang": "zh",
                                           "X-Requested-With": "XMLHttpRequest"})

    # -- low level -------------------------------------------------------
    def _call(self, method: str, path: str, *, json: dict | None = None, _retry: bool = True) -> dict:
        # RuoYi convention; Chrome strips Authorization from HARs, so this is an assumption
        # to verify against a real session.
        headers = {"Authorization": f"Bearer {self._tokens.get()}"}
        resp = self._http.request(method, path, json=json, headers=headers)
        if resp.status_code == 401 and _retry:
            self._tokens.refresh()
            return self._call(method, path, json=json, _retry=False)
        resp.raise_for_status()
        body = resp.json()
        code = body.get("code")
        if code == CODE_OK:
            return body
        if code == CODE_RATE_LIMITED:
            raise DmsRateLimited(code, body.get("msg", ""))
        if code == CODE_UNAUTHORIZED:
            if _retry:
                self._tokens.refresh()
                return self._call(method, path, json=json, _retry=False)
            raise DmsAuthError(code, body.get("msg", ""))
        raise DmsError(code, body.get("msg", ""))

    # -- operations ------------------------------------------------------
    def search_by_phone(self, phone: str) -> list[Staff]:
        body = self._call("POST", "/bas-baseapi/pc/user-info/externalStaffUserPage/desensitize",
                          json={"exactUserName": "", "phoneNumber": phone,
                                "userType": self._user_type, "pageNum": 1, "pageSize": 10})
        records = (body.get("data") or {}).get("records") or []
        return [Staff(user_id_str=r["userIdStr"], user_no=str(r.get("userNo", "")),
                      name_masked=r.get("userName") or "", phone_masked=r.get("phoneNumber") or "",
                      group_names=r.get("groupNames") or "", post_name=r.get("postName") or "",
                      status=str(r.get("status", ""))) for r in records]

    def reset_and_send(self, user_id_str: str, email: str) -> None:
        self._call("GET", f"/bas-baseapi/pc/user-info/resetPwd/{user_id_str}")
        self._call("POST", "/bas-baseapi/pc/user-info/sendUserPwd",
                   json={"email": email, "userId": user_id_str})

    # -- temp-worker provisioning (endpoints captured from a browser HAR) ---------------
    def next_user_no(self) -> str:
        return str(self._call("GET", "/base/user-info/getUserNo")["data"])

    def find_group(self, station: str) -> tuple[int, str] | None:
        """Station (e.g. DEN01) -> (groupId, region name) from the active group tree."""
        data = self._call("GET", "/bas-baseapi/pc/auth-group/activeGroupTree/1").get("data") or []

        def walk(nodes, region):
            for n in nodes or []:
                if n.get("groupName", "").upper() == station.upper() and n.get("type") == 3:
                    return n["groupId"], region
                hit = walk(n.get("childsNode"), n["groupName"] if n.get("type") == 7 else region)
                if hit:
                    return hit
            return None
        return walk(data, "")

    def find_dept_id(self, name: str) -> int | None:
        data = self._call("POST", "/bas-baseapi/pc/dept-info/treeListV2", json={}).get("data") or []

        def walk(nodes):
            for n in nodes or []:
                if n.get("deptName") == name:
                    return n["deptId"]
                hit = walk(n.get("children"))
                if hit is not None:
                    return hit
            return None
        return walk(data)

    def find_post_id(self, group_id: int, post_name: str) -> int | None:
        body = self._call("GET", f"/bas-baseapi/pc/group-info/listGroupPostLessCurrWeight?groupId={group_id}")
        for p in body.get("data") or []:
            if p.get("postName") == post_name:
                return p["postId"]
        return None

    def create_temp_worker(self, *, user_no: str, name: str, phone: str, dept_id: int,
                           group_id: int, post_id: int, country: str = "US") -> str:
        """userMold=1 -> 临时工, userType=00 -> internal. Returns the encrypted userIdStr."""
        body = self._call("POST", "/bas-baseapi/pc/user-info/internalStaffInformalUserAdd", json={
            "userNo": user_no, "userName": name, "status": "0", "userMold": "1", "openLogin": 0,
            "userType": "00", "country": country, "depts": [dept_id], "phoneNumber": phone,
            "baseUserGroupsDTOList": [{"groupId": group_id, "postList": [post_id]}]})
        return body["data"]["userId"]

    def find_internal_by_phone(self, phone: str) -> list[Staff]:
        body = self._call("POST", "/bas-baseapi/pc/user-info/internalStaffUserPage/desensitize",
                          json={"userNo": "", "jobNumber": "", "userName": "", "phoneNumber": phone,
                                "postId": "", "status": "", "userType": "00", "userMold": "",
                                "pageNum": 1, "pageSize": 10})
        records = (body.get("data") or {}).get("records") or []
        return [Staff(user_id_str=r["userIdStr"], user_no=str(r.get("userNo", "")),
                      name_masked=r.get("userName") or "", phone_masked=r.get("phoneNumber") or "",
                      group_names=r.get("groupNames") or "", post_name=r.get("postName") or "",
                      status=str(r.get("status", "")), user_id=int(r.get("userId") or 0),
                      user_mold=str(r.get("userMold", ""))) for r in records]

    def system_type(self, label: str) -> int | None:
        for t in self._call("GET", "/base/menu/getMenuSystemType").get("data") or []:
            if t.get("label") == label:
                return t["key"]
        return None

    def get_menu_tree(self, system_type: int) -> list[dict]:
        return self._call("GET", f"/base/menu/getTreeList/{system_type}").get("data") or []

    def bind_menus(self, user_id_str: str, entries: list[dict]) -> None:
        self._call("POST", "/bas-baseapi/pc/user-info/userBindMenu",
                   json={"list": entries, "userIdStr": user_id_str})

    def send_pwd(self, user_id_str: str, email: str) -> None:
        self._call("POST", "/bas-baseapi/pc/user-info/sendUserPwd",
                   json={"email": email, "userId": user_id_str})
