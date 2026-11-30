"""DMS client shared by all features.

External staff (HAR-verified):
  POST /bas-baseapi/pc/user-info/externalStaffUserPage/desensitize   search by phone
  POST /bas-baseapi/pc/user-info/getUserDetail                       full record {userIdStr}
  POST /bas-baseapi/pc/user-info/externalStaffUserUpdate             save the 修改 dialog
  GET  /bas-baseapi/pc/user-info/resetPwd/{userIdStr}                reset password
  POST /bas-baseapi/pc/user-info/sendUserPwd                         email it {email, userId}
Internal staff (内部员工管理 tab, HAR-verified):
  POST /bas-baseapi/pc/user-info/internalStaffUserPage/desensitize   search (jobNumber / phoneNumber, userType "00")
  POST /bas-baseapi/pc/user-info/getUserDetail                       same as external: full record incl. email
  GET  /bas-baseapi/pc/user-info/resetPwd/{userIdStr}                reset; no sendUserPwd call is made, DMS mails
                                                                     the stored address itself (to confirm in testing)

status: "0" = 在职, "1" = 离职.  Auth: `Authorization: Bearer <JWT>` + static `auth-tag-x`.
"""
from __future__ import annotations

import logging
import re
import os
import threading
import time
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
    job_number: str = ""


class TokenProvider(Protocol):
    def get(self) -> str: ...
    def refresh(self) -> str: ...


class StaticTokenProvider:
    """DEV: a Bearer token copied from a browser session. It expires.
    With a `fallback` (e.g. LoginTokenProvider) an expired token is replaced by a fresh login."""

    def __init__(self, token: str, fallback: "TokenProvider | None" = None):
        self._token, self._fallback = token, fallback

    def get(self) -> str:
        return self._token

    def refresh(self) -> str:
        if self._fallback is None:
            raise DmsAuthError(CODE_UNAUTHORIZED, "token expired; set DMS_USERNAME/DMS_PASSWORD for auto login")
        self._token = self._fallback.refresh()
        return self._token


class LoginNeedsHuman(DmsAuthError):
    """Auto login got stuck (captcha / unexpected page): a person must log in or supply a token."""


def _browser_login(username: str, password: str, login_url: str, timeout_s: float) -> str:
    """Log in through the real DMS login page in headless Chromium (the page encrypts the
    password itself) and return the Bearer token the page then sends to the API."""
    from playwright.sync_api import sync_playwright  # lazy: only needed for auto login

    token: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--no-sandbox"],
                                     executable_path=os.getenv("CHROMIUM_PATH") or None)
        try:
            page = browser.new_page()

            def on_request(req) -> None:
                auth = req.headers.get("authorization", "")
                if auth.lower().startswith("bearer ") and "/prod-api/" in req.url and not token:
                    token.append(auth[7:].strip())

            page.on("request", on_request)
            page.goto(login_url, wait_until="networkidle", timeout=timeout_s * 1000)
            page.locator("input[type=text]").first.fill(username)
            page.locator("input[type=password]").first.fill(password)
            # The login page has a mandatory "I agree to the Terms of Use / Privacy Policy" box
            # (and an optional "Remember password" one that must stay untouched).
            for box in page.locator("input[type=checkbox]").all():
                label = box.locator("xpath=ancestor::label[1]")
                text = label.inner_text() if label.count() else ""
                if re.search(r"agree|同意", text, re.I) and not box.is_checked():
                    box.check(force=True)
            page.locator("button[type=submit]").first.click()
            deadline = time.time() + timeout_s
            while not token and time.time() < deadline:
                page.wait_for_timeout(500)
        finally:
            browser.close()
    if not token:
        raise LoginNeedsHuman(CODE_UNAUTHORIZED, "auto login got no token (captcha or wrong credentials?)")
    return token[0]


class LoginTokenProvider:
    """Auto login via headless browser (see _browser_login). Caches the token; refresh() logs in again.
    If a captcha or bad credentials block it, raises LoginNeedsHuman (the bot then DMs the owner)."""

    def __init__(self, username: str, password: str, login_url: str = "https://dms.gofoexpress.com/login",
                 timeout_s: float = 45, login=_browser_login):
        self.username, self.password, self.login_url = username, password, login_url
        self._timeout, self._login = timeout_s, login
        self._token = ""
        self._lock = threading.Lock()

    def get(self) -> str:
        with self._lock:
            if not self._token:
                self._token = self._do_login()
            return self._token

    def refresh(self) -> str:
        with self._lock:
            self._token = self._do_login()
            return self._token

    def _do_login(self) -> str:
        if not (self.username and self.password):
            raise LoginNeedsHuman(CODE_UNAUTHORIZED, "DMS_USERNAME / DMS_PASSWORD not set")
        log.info("DMS auto login as %s", self.username[:2] + "***")
        return self._login(self.username, self.password, self.login_url, self._timeout)


def digits(s: str) -> str:
    return "".join(c for c in s if c.isdigit())


def same_phone(a: str, b: str) -> bool:
    """Compare ignoring country code / formatting (last 10 digits)."""
    da, db = digits(a), digits(b)
    return bool(da and db) and da[-10:] == db[-10:]


def build_phone_change_payload(detail: dict, phone: str, captcha: str) -> dict:
    """Rebuild the body the DMS 修改 dialog sends, with a new phone number + its SMS captcha.
    (HAR-verified: sendSmsCaptcha texts the NEW number first, then this call carries the code
    the recipient read off that text, as `phoneCaptcha`.)"""
    payload = build_update_payload(detail, str(detail.get("status", "")))
    payload["phoneNumber"] = phone
    payload["phoneCaptcha"] = captcha
    return payload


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
                 transport: httpx.BaseTransport | None = None, rate_limit_wait_s: float = 30,
                 sleep=time.sleep):
        self._tokens = tokens
        self._wait, self._sleep = rate_limit_wait_s, sleep
        self._http = httpx.Client(base_url=base_url, timeout=15, transport=transport,
                                  headers={"auth-tag-x": auth_tag, "lang": "zh",
                                           "X-Requested-With": "XMLHttpRequest"})

    def _call(self, method: str, path: str, *, json: dict | None = None, _retry: bool = True,
              retry_limited: int = 0) -> dict:
        """retry_limited: how many times to wait and retry on DMS's 1100020 "请求频繁".
        A rejected request was not executed (data=null), so retrying a write is safe; only
        reset calls opt in, searches/reads just fail fast."""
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
            if retry_limited > 0:
                log.warning("DMS rate limited on %s, retrying in %ss", path.split("/")[-2], self._wait)
                self._sleep(self._wait)
                return self._call(method, path, json=json, _retry=_retry, retry_limited=retry_limited - 1)
            raise DmsRateLimited(code, body.get("msg", ""))
        if code == CODE_UNAUTHORIZED:
            if _retry:
                self._tokens.refresh()
                return self._call(method, path, json=json, _retry=False)
            raise DmsAuthError(code, body.get("msg", ""))
        raise DmsError(code, body.get("msg", ""))

    def keepalive(self) -> None:
        self._call("GET", "/system/config/configKey/base.area.code.list")

    # -- search ----------------------------------------------------------
    @staticmethod
    def _staff(r: dict, kind: str) -> Staff:
        return Staff(kind=kind, user_id_str=r["userIdStr"], user_no=str(r.get("userNo", "")),
                     name_masked=r.get("userName") or "", phone_masked=r.get("phoneNumber") or "",
                     group_names=r.get("groupNames") or "", post_name=r.get("postName") or "",
                     status=str(r.get("status", "")), job_number=r.get("jobNumber") or "")

    def search_external_by_phone(self, phone: str) -> list[Staff]:
        body = self._call("POST", "/bas-baseapi/pc/user-info/externalStaffUserPage/desensitize",
                          json={"exactUserName": "", "phoneNumber": phone, "userType": "01",
                                "pageNum": 1, "pageSize": 10})
        return [self._staff(r, EXTERNAL) for r in (body.get("data") or {}).get("records") or []]

    def _search_internal(self, **filters: str) -> list[Staff]:
        payload = {"userNo": "", "jobNumber": "", "userName": "", "phoneNumber": "", "postId": "",
                   "status": "", "userType": "00", "userMold": "", "pageNum": 1, "pageSize": 10}
        payload.update(filters)
        body = self._call("POST", "/bas-baseapi/pc/user-info/internalStaffUserPage/desensitize", json=payload)
        return [self._staff(r, INTERNAL) for r in (body.get("data") or {}).get("records") or []]

    def search_internal_by_phone(self, phone: str) -> list[Staff]:
        return self._search_internal(phoneNumber=phone)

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
        self._call("GET", f"/bas-baseapi/pc/user-info/resetPwd/{user_id_str}", retry_limited=1)
        self._call("POST", "/bas-baseapi/pc/user-info/sendUserPwd",
                   json={"email": email, "userId": user_id_str}, retry_limited=1)

    def send_sms_captcha(self, area_code: str, phone: str) -> None:
        """Ask DMS to text a verification code to `phone` (the NEW number being set)."""
        self._call("POST", "/bas-baseapi/web/sms/sendSmsCaptcha",
                   json={"appid": "web", "areaCode": area_code, "phone": phone})

    def update_external_phone(self, detail: dict, phone: str, captcha: str) -> None:
        body = self._call("POST", "/bas-baseapi/pc/user-info/externalStaffUserUpdate",
                          json=build_phone_change_payload(detail, phone, captcha))
        if body.get("data") is not True:
            raise DmsError(body.get("code"), f"update returned data={body.get('data')!r}")

    # -- internal staff --------------------------------------------------
    def find_internal_email_by_employee_no(self, employee_no: str) -> str | None:
        """Lark employee_no (e.g. GL700509) -> DMS internal staff jobNumber -> email.

        DMS search is a fuzzy match, so we only accept a record whose jobNumber equals the
        employee_no exactly (case-insensitive) and who is still active. None if not found."""
        want = employee_no.strip().upper()
        if not want:
            return None
        exact = [c for c in self._search_internal(jobNumber=want) if c.job_number.strip().upper() == want]
        if not exact:
            return None
        if len(exact) > 1:
            raise DmsError(None, f"{len(exact)} internal staff share jobNumber {want}")
        if exact[0].status != ACTIVE:
            return None
        return (self.get_detail(exact[0].user_id_str).get("email") or "").strip() or None

    def reset_internal(self, user_id_str: str) -> None:
        """Reset an internal employee's password; DMS mails it to the address it stores."""
        self._call("GET", f"/bas-baseapi/pc/user-info/resetPwd/{user_id_str}", retry_limited=1)
