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

# --- Temp-worker provisioning endpoints -------------------------------------------------
# !! NOT yet captured from a HAR. These are best guesses following the existing
# !! /bas-baseapi/pc/user-info/* naming; verify each path + body against a real browser
# !! session (内部员工管理 -> 新增临时工 / 菜单分配) and fix here. Nothing else needs to change.
EP_ORG_TREE = "/bas-baseapi/pc/dept/tree"
EP_ADD_TEMP = "/bas-baseapi/pc/user-info/addTempUser"
EP_INTERNAL_SEARCH = "/bas-baseapi/pc/user-info/internalStaffUserPage"
EP_MENU_TREE = "/bas-baseapi/pc/user-menu/tree"          # per user + client tab (站点PDA)
EP_MENU_ASSIGN = "/bas-baseapi/pc/user-menu/assign"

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

    # -- temp-worker provisioning (endpoints above are unverified) ---------------------
    def find_org_id(self, name: str):
        """Depth-first search of the organisation tree for a node whose label equals `name`."""
        body = self._call("GET", EP_ORG_TREE)

        def walk(nodes):
            for n in nodes or []:
                if (n.get("label") or n.get("deptName")) == name:
                    return n.get("id") or n.get("deptId")
                hit = walk(n.get("children"))
                if hit is not None:
                    return hit
            return None
        return walk(body.get("data") or [])

    def create_temp_worker(self, *, name: str, phone: str, org_id, email: str) -> None:
        self._call("POST", EP_ADD_TEMP, json={"userName": name, "phoneNumber": phone,
                                              "deptId": org_id, "email": email})

    def find_internal_by_phone(self, phone: str) -> list[Staff]:
        body = self._call("POST", EP_INTERNAL_SEARCH,
                          json={"phoneNumber": phone, "pageNum": 1, "pageSize": 10})
        records = (body.get("data") or {}).get("records") or []
        return [Staff(user_id_str=str(r.get("userIdStr") or r.get("userId")),
                      user_no=str(r.get("userNo", "")), name_masked=r.get("userName") or "",
                      phone_masked=r.get("phoneNumber") or "", group_names=r.get("groupNames") or "",
                      post_name=r.get("postName") or "", status=str(r.get("status", "")))
                for r in records]

    def get_menu_tree(self, user_id_str: str, tab: str) -> list[dict]:
        body = self._call("POST", EP_MENU_TREE, json={"userId": user_id_str, "clientName": tab})
        return body.get("data") or []

    def assign_menus(self, user_id_str: str, tab: str, checked: list, half_checked: list) -> None:
        self._call("POST", EP_MENU_ASSIGN, json={"userId": user_id_str, "clientName": tab,
                                                 "menuIds": checked, "halfCheckedIds": half_checked})
