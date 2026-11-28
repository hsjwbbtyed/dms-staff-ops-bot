"""DMS client shared by all features.

External staff (HAR-verified):
  POST /bas-baseapi/pc/user-info/externalStaffUserPage/desensitize   search by phone
  POST /bas-baseapi/pc/user-info/getUserDetail                       full record {userIdStr}
  POST /bas-baseapi/pc/user-info/externalStaffUserUpdate             save the 修改 dialog
  GET  /bas-baseapi/pc/user-info/resetPwd/{userIdStr}                reset password
  POST /bas-baseapi/pc/user-info/sendUserPwd                         email it {email, userId}
Internal staff (内部员工管理 tab): endpoints NOT captured yet -> DmsNotSupported (see TODO).

status: "0" = 在职, "1" = 离职.  Auth: `Authorization: Bearer <JWT>` + static `auth-tag-x`.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Protocol

import httpx

log = logging.getLogger(__name__)

CODE_OK = 200
CODE_UNAUTHORIZED = 401
CODE_RATE_LIMITED = 1100020        # "请求频繁"
ACTIVE, LEFT = "0", "1"
STATUS_NAME = {ACTIVE: "在职", LEFT: "离职"}
EXTERNAL, INTERNAL = "external", "internal"


class DmsError(Exception):
    def __init__(self, code: int | None, msg: str = ""):
        super().__init__(f"DMS error code={code} msg={msg}")
        self.code, self.msg = code, msg


class DmsAuthError(DmsError):
    pass


class DmsRateLimited(DmsError):
    pass


class DmsNotSupported(DmsError):
    """Endpoint not captured / implemented yet."""


@dataclass(frozen=True)
class Staff:
    kind: str             # EXTERNAL | INTERNAL
    user_id_str: str      # encrypted id used by reset/send
    user_no: str
    name_masked: str
    phone_masked: str
    group_names: str
    post_name: str
    status: str


class TokenProvider(Protocol):
    def get(self) -> str: ...
    def refresh(self) -> str: ...


class StaticTokenProvider:
    """DEV: a Bearer token copied from a browser session. It expires."""

    def __init__(self, token: str):
        self._token = token

    def get(self) -> str:
        return self._token

    def refresh(self) -> str:
        raise DmsAuthError(CODE_UNAUTHORIZED, "token expired; log in again / implement LoginTokenProvider")


class LoginTokenProvider:
    """TODO: POST /bas-baseapi/pc/login (password encrypted client-side, occasional captcha).
    Ask the DMS admin for a captcha-free service account or a long-lived token."""

    def __init__(self, username: str, password: str):
        self.username, self.password = username, password

    def get(self) -> str:
        raise NotImplementedError("login flow not implemented yet")

    refresh = get


def digits(s: str) -> str:
    return "".join(c for c in s if c.isdigit())


def same_phone(a: str, b: str) -> bool:
    """Compare ignoring country code / formatting (last 10 digits)."""
    da, db = digits(a), digits(b)
    return bool(da and db) and da[-10:] == db[-10:]


def build_update_payload(detail: dict, status: str) -> dict:
    """Rebuild the body the DMS 修改 dialog sends, with a new status."""
    groups = detail.get("baseUserGroupsInfoVOS") or []
    return {
        "userId": detail["userId"], "userName": detail.get("userName"), "status": status,
        "userMold": detail.get("userMold"), "areaCode": detail.get("areaCode"),
        "email": detail.get("email", ""), "checkPhone": detail.get("checkPhone"),
        "userNo": detail.get("userNo"), "openLogin": detail.get("openLogin", 0), "userType": "01",
        "isMultiDelivery": detail.get("isMultiDelivery", 0), "depts": detail.get("depts") or [],
        "groups": detail.get("groups") or [], "datetimeFormat": detail.get("datetimeFormat"),
        "country": detail.get("country"), "jobNumber": detail.get("jobNumber"),
        "source": detail.get("source", 0), "checkPhoneName": detail.get("checkPhoneName"),
        "roles": detail.get("roles"), "phoneNumber": detail.get("phoneNumber"),
        "baseUserGroupsDTOList": [{"groupId": g["groupId"], "postList": g.get("postList") or []}
                                  for g in groups],
    }


class DmsClient:
    def __init__(self, base_url: str, auth_tag: str, tokens: TokenProvider,
                 transport: httpx.BaseTransport | None = None):
        self._tokens = tokens
        self._http = httpx.Client(base_url=base_url, timeout=15, transport=transport,
                                  headers={"auth-tag-x": auth_tag, "lang": "zh",
                                           "X-Requested-With": "XMLHttpRequest"})

    def _call(self, method: str, path: str, *, json: dict | None = None, _retry: bool = True) -> dict:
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

    def keepalive(self) -> None:
        self._call("GET", "/system/config/configKey/base.area.code.list")

    # -- external staff --------------------------------------------------
    def search_external_by_phone(self, phone: str) -> list[Staff]:
        body = self._call("POST", "/bas-baseapi/pc/user-info/externalStaffUserPage/desensitize",
                          json={"exactUserName": "", "phoneNumber": phone, "userType": "01",
                                "pageNum": 1, "pageSize": 10})
        records = (body.get("data") or {}).get("records") or []
        return [Staff(kind=EXTERNAL, user_id_str=r["userIdStr"], user_no=str(r.get("userNo", "")),
                      name_masked=r.get("userName") or "", phone_masked=r.get("phoneNumber") or "",
                      group_names=r.get("groupNames") or "", post_name=r.get("postName") or "",
                      status=str(r.get("status", ""))) for r in records]

    def get_detail(self, user_id_str: str) -> dict:
        body = self._call("POST", "/bas-baseapi/pc/user-info/getUserDetail",
                          json={"userIdStr": user_id_str})
        if not body.get("data"):
            raise DmsError(None, "empty user detail")
        return body["data"]

    def update_external(self, detail: dict, status: str) -> None:
        body = self._call("POST", "/bas-baseapi/pc/user-info/externalStaffUserUpdate",
                          json=build_update_payload(detail, status))
        if body.get("data") is not True:
            raise DmsError(body.get("code"), f"update returned data={body.get('data')!r}")

    def reset_external_and_send(self, user_id_str: str, email: str) -> None:
        self._call("GET", f"/bas-baseapi/pc/user-info/resetPwd/{user_id_str}")
        self._call("POST", "/bas-baseapi/pc/user-info/sendUserPwd",
                   json={"email": email, "userId": user_id_str})

    # -- internal staff (TODO: capture a HAR of the 内部员工管理 tab) ------
    def search_internal_by_phone(self, phone: str) -> list[Staff]:
        raise DmsNotSupported(None, "internal staff search not captured yet")

    def find_internal_email_by_employee_no(self, employee_no: str) -> str | None:
        """Look up an internal employee by Lark 工号 and return the email stored in DMS."""
        raise DmsNotSupported(None, "internal staff lookup by employee no not captured yet")

    def reset_internal(self, user_id_str: str) -> None:
        """Reset an internal employee's password; DMS mails it to the stored address."""
        raise DmsNotSupported(None, "internal staff reset not captured yet")
