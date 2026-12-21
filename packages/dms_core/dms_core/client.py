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

External staff organisations + posts (HAR-verified):
  GET  /bas-baseapi/pc/group-info/listGroupPostLessCurrWeight?groupId=  posts the operator may assign in that group
  POST /bas-baseapi/pc/user-info/externalStaffUserUpdate             baseUserGroupsDTOList:[{groupId, postList}];
       DMS refuses a second 车队 (type 2): code 500 "所属组织不能有多个供应商"

Menu permissions (内部员工 → 菜单分配, HAR-verified):
  GET  /bas-baseapi/pc/auth-group/getActiveAuthGroupDropBox          flat list of all 所属组织 {groupId, groupName}
  POST /bas-baseapi/pc/user-info/internalStaffUserPage/desensitize   also filters by groupId (所属组织) / userMold ("1" = 临时工)
  GET  /base/menu/getMenuSystemType                                  menu systems [{key, label}], e.g. 4 = 站点PDA
  GET  /base/menu/getTreeList/{systemType}                           menu tree [{menuId, menuName, children}]
  POST /bas-baseapi/pc/user-info/getUserBindMenu {userIdStr}         menus the user already has
  POST /bas-baseapi/pc/user-info/userBindMenu                        APPENDS menus: {list:[{menuId,userId,systemType,parentNode?}], userIdStr}

status: "0" = 在职, "1" = 离职.  Auth: `Authorization: Bearer <JWT>` + static `auth-tag-x`.
"""
from __future__ import annotations

import logging
import re
import os
import threading
import time
from dataclasses import dataclass, replace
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
    user_id: int = 0      # numeric id, from the search record (userBindMenu needs it); 0 = not given
    mold: str = ""        # userMold from the search record: "1" 临时工, "0" 正式员工
    name: str = ""        # real name / full phone from the detail record (cards show these); "" = not looked up
    phone: str = ""


TEMP_WORKER = "1"             # userMold value of 临时工


@dataclass(frozen=True)
class Group:
    """所属组织 (e.g. DFW01 = groupId 14). type: 3 = 站点, 2 = 车队/供应商 (e.g. LDJ-M88), 0 = unknown."""
    group_id: int
    name: str
    type: int = 0
    parent_id: int = 0       # a 车队's parent is its 站点 (HAR: getActiveAuthGroupDropBox carries parentId)


@dataclass(frozen=True)
class TempWorker:
    """An internal-staff row with userMold == "1" (临时工)."""
    user_id: int          # numeric id, needed by userBindMenu
    user_id_str: str
    user_no: str
    name_masked: str
    status: str
    groups: tuple[str, ...]     # all 所属组织 names of this person
    phone: str = ""             # full phone, filled when found by phone number or revealed from the detail record
    mold: str = TEMP_WORKER     # userMold: "1" 临时工, "0" 正式员工
    name: str = ""              # real name from the detail record ("" = only the masked search name is known)
    depts: tuple[str, ...] = ()  # 部门 names (the list's deptNames column)
    job_number: str = ""        # 员工工号 (GL…), what people call the 工号; user_no is DMS's own 员工编号


PAGE_SIZE, MAX_PAGES = 50, 40


class TokenProvider(Protocol):
    def get(self) -> str: ...
    def refresh(self, stale: str = "") -> str:
        """A new token. `stale` = the token the failed request used: if the provider already holds a different one,
        another thread has just refreshed it and that token is returned without logging in again."""
        ...


class StaticTokenProvider:
    """DEV: a Bearer token copied from a browser session. It expires.
    With a `fallback` (e.g. LoginTokenProvider) an expired token is replaced by a fresh login."""

    def __init__(self, token: str, fallback: "TokenProvider | None" = None):
        self._token, self._fallback = token, fallback
        self._lock = threading.Lock()

    def get(self) -> str:
        return self._token

    def refresh(self, stale: str = "") -> str:
        with self._lock:
            if stale and self._token != stale:
                return self._token                    # another thread already replaced the expired token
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

    def refresh(self, stale: str = "") -> str:
        with self._lock:
            if stale and self._token and self._token != stale:
                return self._token                    # someone else logged in while this call waited for the lock
            self._token = self._do_login()
            return self._token

    def _do_login(self) -> str:
        if not (self.username and self.password):
            raise LoginNeedsHuman(CODE_UNAUTHORIZED, "DMS_USERNAME / DMS_PASSWORD not set")
        log.info("DMS auto login as %s", self.username[:2] + "***")
        try:
            return self._login(self.username, self.password, self.login_url, self._timeout)
        except DmsError:
            raise
        except Exception as e:  # noqa: BLE001 - browser missing / crashed / page changed: never an "unhandled error"
            hint = (" 服务器上没有可用的 Chromium：运行 `./venv/bin/playwright install chromium` 和 "
                    "`sudo ./venv/bin/playwright install-deps chromium`，或改用令牌插件。"
                    if "playwright install" in str(e) or "Executable doesn't exist" in str(e) else "")
            raise LoginNeedsHuman(CODE_UNAUTHORIZED, f"auto login failed: {type(e).__name__}: {str(e)[:200]}.{hint}") from e


class PluginTokenProvider:
    """Tokens from the dms-token-plugin (https://… zip, `pip install` its wheel): it logs in by API with a dedicated
    account (credentials only in the plugin's own login file, never in the bot's env), checks the token against
    /getInfo and writes it to `target_env`. get() reuses a valid token; refresh() (called on a 401) forces a new
    login. Same account must not log in anywhere else, or the plugin and the other login kick each other off."""

    def __init__(self, config: str, target_env: str, target_key: str = "DMS_TOKEN", ensure=None, timeout_s: float = 120):
        self.config, self.target_env, self.target_key, self._timeout = config, target_env, target_key, timeout_s
        self._ensure, self._token, self._lock = ensure, "", threading.Lock()

    def _run(self, force: bool) -> str:
        ensure = self._ensure
        if ensure is None:
            try:
                from dms_token_plugin import ensure_token as ensure   # lazy: only when this provider is used
            except ImportError as e:
                raise LoginNeedsHuman(CODE_UNAUTHORIZED, "dms-token-plugin is not installed") from e
        try:
            return ensure(self.config, self.target_env, target_key=self.target_key, force=force,
                          timeout=self._timeout, system="dms")
        except DmsError:
            raise
        except Exception as e:  # noqa: BLE001 - whatever the plugin raises is a login problem, not a bot crash
            raise LoginNeedsHuman(CODE_UNAUTHORIZED, f"token plugin failed: {type(e).__name__}: {str(e)[:200]}") from e

    def get(self) -> str:
        with self._lock:
            if not self._token:
                self._token = self._run(False)
            return self._token

    def refresh(self, stale: str = "") -> str:
        with self._lock:
            if stale and self._token and self._token != stale:
                return self._token                    # someone else forced a fresh token while this call waited
            self._token = self._run(True)
            return self._token


def digits(s: str) -> str:
    return "".join(c for c in s if c.isdigit())


def same_phone(a: str, b: str) -> bool:
    """The record's number is the one asked for. Formatting is ignored; digits must be equal. The one tolerance is a country
    code: when one side is a plain 10-digit number, the other may carry a prefix in front of it (+1 …). Numbers of any other
    length (labour workers' hand-typed accounts) are compared whole, never by their last 10 digits."""
    da, db = digits(a), digits(b)
    if not (da and db):
        return False
    if da == db:
        return True
    if len(da) == 10 or len(db) == 10:
        return da[-10:] == db[-10:]
    return False


def _us_variants(phone: str) -> list[str]:
    """The number as typed first; a "1" + 10 digits is also tried without the 1 (the way DMS stores US numbers)."""
    return [phone] + ([phone[1:]] if len(phone) == 11 and phone[0] == "1" else [])


def build_phone_change_payload(detail: dict, phone: str, captcha: str) -> dict:
    """Rebuild the body the DMS 修改 dialog sends, with a new phone number + its SMS captcha.
    (HAR-verified: sendSmsCaptcha texts the NEW number first, then this call carries the code
    the recipient read off that text, as `phoneCaptcha`.)"""
    payload = build_update_payload(detail, str(detail.get("status", "")))
    payload["phoneNumber"] = phone
    payload["phoneCaptcha"] = captcha
    return payload


def build_update_payload(detail: dict, status: str, group_dtos: list[dict] | None = None) -> dict:
    """Rebuild the body the DMS 修改 dialog sends, with a new status and optionally new group/post assignments.
    `groups` stays as DMS returned it, exactly like the page does when organisations are added (HAR)."""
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
        "baseUserGroupsDTOList": group_dtos if group_dtos is not None else
        [{"groupId": g["groupId"], "postList": g.get("postList") or []} for g in groups],
    }


def per_user(fn):
    """Run a service's execute step for one employee at a time (first argument = that employee's id string): two
    confirmed cards for the same person must not both read the old record and overwrite each other."""
    import functools

    @functools.wraps(fn)
    def wrapper(self, user_id_str, *a, **k):
        with self.dms._user_lock(str(user_id_str)):
            return fn(self, user_id_str, *a, **k)
    return wrapper


class DmsClient:
    def __init__(self, base_url: str, auth_tag: str, tokens: TokenProvider,
                 transport: httpx.BaseTransport | None = None, rate_limit_wait_s: float = 30,
                 sleep=time.sleep):
        self._tokens = tokens
        self._wait, self._sleep = rate_limit_wait_s, sleep
        self._cache: dict = {}
        self._menu_locks: dict[str, threading.Lock] = {}     # one read-modify-write of a user's menu list at a time
        self._cache_lock = threading.Lock()
        self._http = httpx.Client(base_url=base_url, timeout=15, transport=transport,
                                  headers={"auth-tag-x": auth_tag, "lang": "zh",
                                           "X-Requested-With": "XMLHttpRequest"})

    def _call(self, method: str, path: str, *, json: dict | None = None, _retry: bool = True,
              retry_limited: int = 0) -> dict:
        """retry_limited: how many times to wait and retry on DMS's 1100020 "请求频繁".
        A rejected request was not executed (data=null), so retrying a write is safe; only
        reset calls opt in, searches/reads just fail fast."""
        used = self._tokens.get()
        headers = {"Authorization": f"Bearer {used}"}
        resp = self._http.request(method, path, json=json, headers=headers)
        if resp.status_code == 401 and _retry:
            self._tokens.refresh(used)
            return self._call(method, path, json=json, _retry=False, retry_limited=retry_limited)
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
                self._tokens.refresh(used)
                return self._call(method, path, json=json, _retry=False, retry_limited=retry_limited)
            raise DmsAuthError(code, body.get("msg", ""))
        raise DmsError(code, body.get("msg", ""))

    TASK_PAGE, WAYBILL_PAGE = 200, 1000          # rows per request when listing a driver's tasks / a task's waybills

    # -- 派送任务 (task-service; read-only, used to back a driver's tasks up before a change) ---------------------------
    def driver_tasks(self, driver_id: int) -> list[dict]:
        """Every 派送任务 assigned to the driver (any status, any date). Same call as the 派送任务列表 page filtered by 预分快递员."""
        rows: list[dict] = []
        page, total = 1, None
        while total is None or len(rows) < total:
            body = self._call("POST", f"/task-service/admin/b3/apple/hubAssignTask/pageList?pageNum={page}&pageSize={self.TASK_PAGE}",
                              json={"numberType": "1", "taskStatus": [], "planStatus": [], "waybillNoStr": "",
                                    "areaIdList": [], "driverIdList": [int(driver_id)]})
            got = body.get("rows") or []
            total = int(body.get("total") or 0)
            rows += got
            if not got:
                break
            page += 1
        return rows

    def task_waybills(self, task_id: int) -> list[dict]:
        """All waybills of one task (the page shows 10 at a time; DMS accepts a big pageSize)."""
        rows: list[dict] = []
        page, total = 1, None
        while total is None or len(rows) < total:
            body = self._call("GET", "/task-service/admin/b3/apple/hubAssignTaskWaybill/findWaybillPageList"
                                     f"?pageNum={page}&pageSize={self.WAYBILL_PAGE}&taskId={int(task_id)}")
            got = body.get("rows") or []
            total = int(body.get("total") or 0)
            rows += got
            if not got:
                break
            page += 1
        return rows

    def keepalive(self) -> None:
        self._call("GET", "/system/config/configKey/base.area.code.list")

    # -- search ----------------------------------------------------------
    @staticmethod
    def _staff(r: dict, kind: str) -> Staff:
        return Staff(kind=kind, user_id_str=r["userIdStr"], user_no=str(r.get("userNo", "")),
                     name_masked=r.get("userName") or "", phone_masked=r.get("phoneNumber") or "",
                     group_names=r.get("groupNames") or "", post_name=r.get("postName") or "",
                     status=str(r.get("status", "")), job_number=r.get("jobNumber") or "",
                     user_id=int(r.get("userId") or 0), mold=str(r.get("userMold", "")))

    def search_external_by_phone(self, phone: str) -> list[Staff]:
        for variant in _us_variants(phone):
            body = self._call("POST", "/bas-baseapi/pc/user-info/externalStaffUserPage/desensitize",
                              json={"exactUserName": "", "phoneNumber": variant, "userType": "01",
                                    "pageNum": 1, "pageSize": 10})
            found = [self._staff(r, EXTERNAL) for r in (body.get("data") or {}).get("records") or []]
            if found:
                return found
        return []

    def search_external_by_name(self, name: str) -> list[Staff]:
        """External staff by full name (the 姓名 box of 外部员工管理: `exactUserName`). The caller must still check each hit's
        own name: this never assumes the server applied the filter."""
        body = self._call("POST", "/bas-baseapi/pc/user-info/externalStaffUserPage/desensitize",
                          json={"exactUserName": name, "phoneNumber": "", "userType": "01", "pageNum": 1, "pageSize": 10})
        return [self._staff(r, EXTERNAL) for r in (body.get("data") or {}).get("records") or []]

    def search_external_by_user_no(self, no: str) -> list[Staff]:
        """External employee number: the 员工ID box of 外部员工管理 (HAR: the filter is `selectUserId`, the id as a string;
        the record's userNo / userId equal it). Only records whose userNo equals it exactly are returned."""
        body = self._call("POST", "/bas-baseapi/pc/user-info/externalStaffUserPage/desensitize",
                          json={"exactUserName": "", "phoneNumber": "", "selectUserId": no, "userType": "01",
                                "pageNum": 1, "pageSize": 10})
        return [c for c in (self._staff(r, EXTERNAL) for r in (body.get("data") or {}).get("records") or [])
                if c.user_no.strip() == no]

    def search_internal_by_name(self, name: str) -> list[Staff]:
        """内部员工管理 → 姓名 box (`userName`). The server may match a part of the name; the caller must still check each
        hit's own detail name, and a full page (10) means there may be more."""
        return self._search_internal(userName=name)

    def search_internal_by_user_no(self, no: str) -> list[Staff]:
        return [c for c in self._search_internal(userNo=no) if c.user_no.strip() == no]

    def _search_internal(self, **filters: str) -> list[Staff]:
        payload = {"userNo": "", "jobNumber": "", "userName": "", "phoneNumber": "", "postId": "",
                   "status": "", "userType": "00", "userMold": "", "pageNum": 1, "pageSize": 10}
        payload.update(filters)
        body = self._call("POST", "/bas-baseapi/pc/user-info/internalStaffUserPage/desensitize", json=payload)
        return [self._staff(r, INTERNAL) for r in (body.get("data") or {}).get("records") or []]

    def search_internal_by_phone(self, phone: str) -> list[Staff]:
        for variant in _us_variants(phone):
            found = self._search_internal(phoneNumber=variant)
            if found:
                return found
        return []

    def search_internal_by_job_number(self, job: str) -> list[Staff]:
        """内部员工管理 → 员工工号 box (the jobNumber filter; userNo is a fuzzy different field). Exact matches only."""
        want = job.strip().upper()
        return [c for c in self._search_internal(jobNumber=want) if c.job_number.strip().upper() == want]

    def reveal_worker(self, w: "TempWorker") -> "TempWorker":
        """The same worker with real name and phone from the detail record. Never raises on a DMS hiccup
        (the masked search values stay); an auth failure still propagates."""
        try:
            d = self.get_detail(w.user_id_str)
        except DmsAuthError:
            raise
        except DmsError:
            return w
        return replace(w, name=d.get("userName") or w.name, phone=d.get("phoneNumber") or w.phone)

    def get_detail(self, user_id_str: str) -> dict:
        body = self._call("POST", "/bas-baseapi/pc/user-info/getUserDetail",
                          json={"userIdStr": user_id_str})
        if not body.get("data"):
            raise DmsError(None, "empty user detail")
        return body["data"]

    def update_external(self, detail: dict, status: str, multi: int | None = None) -> None:
        payload = build_update_payload(detail, status)
        if multi is not None:                                  # 多人派送 switch (HAR: isMultiDelivery 0/1)
            payload["isMultiDelivery"] = int(multi)
        body = self._call("POST", "/bas-baseapi/pc/user-info/externalStaffUserUpdate", json=payload)
        if body.get("data") is not True:
            raise DmsError(body.get("code"), f"update returned data={body.get('data')!r}")

    def group_posts(self, group_id: int) -> list[tuple[int, str, str]]:
        """Posts the operator may assign inside a group: [(postId, postName, postCode)]."""
        body = self._call("GET", f"/bas-baseapi/pc/group-info/listGroupPostLessCurrWeight?groupId={group_id}")
        return [(int(p["postId"]), str(p.get("postName") or ""), str(p.get("postCode") or ""))
                for p in body.get("data") or [] if p.get("postId") is not None]

    def group_suppliers(self, names: list[str]) -> dict[str, tuple[str, str]]:
        """Organisation name (casefolded) -> (supplierId, supplierName), for the 启用 ones that have a supplier (车队).
        HAR: POST group-info/listAllWeb/desensitize {"groupNameList": [...], "status": "0"}. Live read: it decides writes."""
        names = sorted({n.strip() for n in names if n and n.strip()})
        if not names:
            return {}
        body = self._call("POST", "/bas-baseapi/pc/group-info/listAllWeb/desensitize",
                          json={"groupNameList": names, "status": "0"})
        out: dict[str, tuple[str, str]] = {}
        for g in body.get("data") or []:
            sid = str(g.get("supplierId") or "").strip()
            if sid and g.get("groupName"):
                out[str(g["groupName"]).strip().casefold()] = (sid, str(g.get("supplierName") or sid))
        return out

    _RENDER_TTL_S = 300

    def _cached(self, key, loader):
        """Small TTL cache for READ-ONLY rendering (organisation names, post names). Never used to decide a write."""
        now = time.time()
        with self._cache_lock:
            hit = self._cache.get(key)
            if hit and now - hit[0] < self._RENDER_TTL_S:
                return hit[1]
        value = loader()
        with self._cache_lock:
            self._cache[key] = (now, value)
        return value

    def list_groups_cached(self) -> list[Group]:
        return self._cached("groups", self.list_groups)

    def group_posts_cached(self, group_id: int) -> list[tuple[int, str, str]]:
        return self._cached(("posts", int(group_id)), lambda: self.group_posts(group_id))

    def update_external_groups(self, detail: dict, group_dtos: list[dict]) -> None:
        """Save an external employee with new organisation/post assignments (status unchanged). Same body as the
        修改 dialog: `groups` stays as DMS returned it, only baseUserGroupsDTOList changes (HAR: add and remove)."""
        body = self._call("POST", "/bas-baseapi/pc/user-info/externalStaffUserUpdate",
                          json=build_update_payload(detail, str(detail.get("status", "0")), group_dtos),
                          retry_limited=1)
        if body.get("data") is not True:
            raise DmsError(body.get("code"), f"update returned data={body.get('data')!r}")

    def update_internal_groups(self, detail: dict, group_dtos: list[dict]) -> None:
        """Save an INTERNAL employee with new organisation/post assignments (status unchanged). HAR (内部员工管理 → 修改):
        POST internalStaffUserUpdate with the same body as the external one but userType "00"; `groups` stays as DMS returned it."""
        payload = build_update_payload(detail, str(detail.get("status", "0")), group_dtos)
        payload["userType"] = "00"
        body = self._call("POST", "/bas-baseapi/pc/user-info/internalStaffUserUpdate", json=payload, retry_limited=1)
        if body.get("data") is not True:
            raise DmsError(body.get("code"), f"update returned data={body.get('data')!r}")

    def update_external_state(self, detail: dict, status: str, group_dtos: list[dict], multi: int | None = None) -> None:
        """Save an external employee with exactly this status and organisation/post list (撤回 restores a snapshot)."""
        payload = build_update_payload(detail, status, group_dtos)
        if multi is not None:
            payload["isMultiDelivery"] = int(multi)
        body = self._call("POST", "/bas-baseapi/pc/user-info/externalStaffUserUpdate", json=payload, retry_limited=1)
        if body.get("data") is not True:
            raise DmsError(body.get("code"), f"update returned data={body.get('data')!r}")

    def update_internal_status(self, detail: dict, status: str) -> None:
        """Save an INTERNAL employee with this status (在职 "0" / 离职 "1"), organisations and posts unchanged. Same body as the
        修改 dialog (HAR-verified for the organisation/post save), userType "00"."""
        payload = build_update_payload(detail, status, None)
        payload["userType"] = "00"
        body = self._call("POST", "/bas-baseapi/pc/user-info/internalStaffUserUpdate", json=payload, retry_limited=1)
        if body.get("data") is not True:
            raise DmsError(body.get("code"), f"update returned data={body.get('data')!r}")

    def reset_external_and_send(self, user_id_str: str, email: str) -> None:
        self._call("GET", f"/bas-baseapi/pc/user-info/resetPwd/{user_id_str}", retry_limited=1)
        self._call("POST", "/bas-baseapi/pc/user-info/sendUserPwd",
                   json={"email": email, "userId": user_id_str}, retry_limited=1)

    # -- creating an internal temp worker (HAR: getUserNo -> internalStaffInformalUserAdd -> sendUserPwd) -----------
    # The six 大区 department groups (ids from the HAR of 内部员工 → 新增: WE 84, GL 85, NE 86, TX 87, MS 88, FL 89). A DMS account sees only the
    # departments its data permission allows (the bot's account shows IT Support + NE Team only), so these are added when the live tree lacks them.
    REGION_DEPTS = (("NE Team", 86), ("FL Team", 89), ("GL Team", 85), ("WE Team", 84), ("MS Team", 88), ("TX Team", 87))

    def _with_regions(self, rows: list, make) -> list:
        have = {str(r[1]).strip().casefold() for r in rows}
        return rows + [make(did, name) for name, did in self.REGION_DEPTS if name.casefold() not in have]

    def departments(self) -> list[tuple[int, str]]:
        """Every department of the 部门 tree as (deptId, deptName). HAR: POST dept-info/treeListV2 {}."""
        body = self._call("POST", "/bas-baseapi/pc/dept-info/treeListV2", json={})
        out: list[tuple[int, str]] = []

        def walk(nodes) -> None:
            for n in nodes or []:
                if n.get("deptId") is not None and n.get("deptName"):
                    out.append((int(n["deptId"]), str(n["deptName"]).strip()))
                walk(n.get("children"))
        walk(body.get("data"))
        return self._with_regions(out, lambda did, name: (did, name))

    def dept_paths(self) -> list[tuple[int, str, str]]:
        """The 部门 tree as the DMS dialog shows it, flattened in tree order: (deptId, deptName, "上级 / 下级 / 本级")."""
        body = self._call("POST", "/bas-baseapi/pc/dept-info/treeListV2", json={})
        out: list[tuple[int, str, str]] = []

        def walk(nodes, trail: list[str]) -> None:
            for n in nodes or []:
                name = str(n.get("deptName") or "").strip()
                if n.get("deptId") is not None and name:
                    out.append((int(n["deptId"]), name, " / ".join(trail + [name])))
                walk(n.get("children"), trail + ([name] if name else []))
        walk(body.get("data"), [])
        return self._with_regions(out, lambda did, name: (did, name, name))

    def dept_paths_cached(self) -> list[tuple[int, str, str]]:
        return self._cached("dept_paths", self.dept_paths)

    def next_user_no(self) -> str:
        no = str(self._call("GET", "/base/user-info/getUserNo").get("data") or "").strip()
        if not no:
            raise DmsError(None, "getUserNo returned nothing")
        return no

    def add_internal_temp(self, user_no: str, phone: str, group_dtos: list[dict], dept_ids: list[int],
                          name: str = "", area_code: str = "", email: str = "") -> str:
        """Create an internal 临时工 (userMold "1"). `name` is the 姓名 of the 新增临时工 form (empty = the phone number, as the page
        did before); `area_code` the 国家编码 (e.g. "+1"; empty = not sent); `email` is optional.
        Returns the encrypted userId (what sendUserPwd wants)."""
        payload = {"userNo": user_no, "userName": name or phone, "status": "0", "userMold": "1", "openLogin": 0, "userType": "00",
                   "country": "US", "depts": list(dept_ids), "phoneNumber": phone, "baseUserGroupsDTOList": group_dtos}
        if area_code:
            payload["areaCode"] = area_code
        if email:
            payload["email"] = email
        body = self._call("POST", "/bas-baseapi/pc/user-info/internalStaffInformalUserAdd", retry_limited=1, json=payload)
        uid = str((body.get("data") or {}).get("userId") or "")
        if not uid:
            raise DmsError(body.get("code"), f"create returned no userId: {body.get('data')!r}")
        return uid

    def uic_info_by_job(self, job: str) -> dict | None:
        """The company's HR record behind an employee number (HAR: GET user-info/getUicInfoByJobNumList?jobNum=GU700043 ->
        {uid, job_number, name, email, freeze_lark}); the 新增 page fills the name and mailbox from it. None = no such employee."""
        from urllib.parse import quote
        body = self._call("GET", f"/bas-baseapi/pc/user-info/getUicInfoByJobNumList?jobNum={quote(job, safe='')}")
        data = body.get("data")
        return data if isinstance(data, dict) and data.get("job_number") else None

    def add_internal_employee(self, user_no: str, job: str, name: str, email: str, phone: str,
                              group_dtos: list[dict], dept_ids: list[int]) -> str:
        """Create a regular internal employee (内部员工 → 新增; HAR: getUserNo -> getUicInfoByJobNumList -> internalStaffUserAdd).
        userMold "0" (正式员工), userType "00". Returns the encrypted userId."""
        body = self._call("POST", "/bas-baseapi/pc/user-info/internalStaffUserAdd", retry_limited=1, json={
            "userNo": user_no, "jobNumber": job, "userName": name, "status": "0", "email": email, "userMold": "0",
            "openLogin": 0, "userType": "00", "country": "US", "depts": list(dept_ids), "phoneNumber": phone,
            "baseUserGroupsDTOList": group_dtos})
        uid = str((body.get("data") or {}).get("userId") or "")
        if not uid:
            raise DmsError(body.get("code"), f"create returned no userId: {body.get('data')!r}")
        return uid

    def add_external(self, user_no: str, name: str, phone: str, email: str, group_dtos: list[dict], multi: bool = False,
                     area_code: str = "+1") -> str:
        """Create an external staff member (外部员工管理 → 新增; HAR: getUserNo -> externalStaffUserAdd -> sendUserPwd).
        userMold "0", userType "01". Returns the encrypted userId (what sendUserPwd wants)."""
        body = self._call("POST", "/bas-baseapi/pc/user-info/externalStaffUserAdd", retry_limited=1, json={
            "userName": name, "status": "0", "userMold": "0", "areaCode": area_code, "email": email, "userNo": user_no,
            "openLogin": 0, "userType": "01", "isMultiDelivery": int(bool(multi)), "phoneNumber": phone,
            "baseUserGroupsDTOList": group_dtos})
        uid = str((body.get("data") or {}).get("userId") or "")
        if not uid:
            raise DmsError(body.get("code"), f"create returned no userId: {body.get('data')!r}")
        return uid

    def send_user_pwd(self, user_id_str: str, email: str) -> None:
        self._call("POST", "/bas-baseapi/pc/user-info/sendUserPwd", json={"email": email, "userId": user_id_str},
                   retry_limited=1)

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

    # -- menu permissions (internal temp workers) -----------------------
    def list_groups(self) -> list[Group]:
        body = self._call("GET", "/bas-baseapi/pc/auth-group/getActiveAuthGroupDropBox")
        return [Group(int(g["groupId"]), str(g["groupName"]).strip(), int(g.get("type") or 0), int(g.get("parentId") or 0))
                for g in body.get("data") or []
                if g.get("groupId") is not None and g.get("groupName")]

    def menu_systems(self) -> list[tuple[int, str]]:
        body = self._call("GET", "/base/menu/getMenuSystemType")
        return [(int(x["key"]), str(x["label"])) for x in body.get("data") or []]

    def menu_tree(self, system_type: int) -> list[dict]:
        return self._call("GET", f"/base/menu/getTreeList/{system_type}").get("data") or []

    def search_temp_workers(self, group_id: int | None, mold: str = TEMP_WORKER, dept_id: int | None = None) -> list[TempWorker]:
        """Every internal employee of this kind (userMold "1" = 临时工 by default, "0" = 正式员工; any status) whose 所属组织 includes
        group_id. Pages through."""
        out: list[TempWorker] = []
        for page in range(1, MAX_PAGES + 1):
            body = self._call("POST", "/bas-baseapi/pc/user-info/internalStaffUserPage/desensitize",
                              json={"userNo": "", "jobNumber": "", "userName": "", "phoneNumber": "",
                                    "status": "", "groupId": group_id if group_id is not None else "", "deptId": dept_id if dept_id is not None else "",
                                    "userType": "00", "userMold": mold, "pageNum": page, "pageSize": PAGE_SIZE})
            data = body.get("data") or {}
            recs = data.get("records") or []
            for r in recs:
                if str(r.get("userMold", "")) != mold:             # never trust the server-side filter alone
                    continue
                out.append(TempWorker(
                    user_id=int(r["userId"]), user_id_str=r["userIdStr"], user_no=str(r.get("userNo", "")),
                    name_masked=r.get("userName") or "", status=str(r.get("status", "")),
                    groups=tuple(x.strip() for x in (r.get("groupNames") or "").split(",") if x.strip()),
                    depts=tuple(x.strip() for x in (r.get("deptNames") or "").split(",") if x.strip())))
            total = data.get("total")
            if not recs or len(recs) < PAGE_SIZE or (isinstance(total, int) and page * PAGE_SIZE >= total):
                return out
        raise DmsError(None, f"more than {MAX_PAGES * PAGE_SIZE} rows for group {group_id}")

    def user_bind_menus(self, user_id_str: str) -> list | None:
        """The user's menus exactly as DMS returns them (ids or dicts; the non-empty shape was never captured)."""
        data = self._call("POST", "/bas-baseapi/pc/user-info/getUserBindMenu",
                          json={"userIdStr": user_id_str}).get("data")
        return data if isinstance(data, list) else None

    def user_menu_ids(self, user_id_str: str) -> set[int] | None:
        """menuIds the user already has; None when the response shape is not recognised
        (then callers must not rely on it)."""
        data = self.user_bind_menus(user_id_str)
        if data is None:
            return None
        ids: set[int] = set()
        for x in data:
            mid = x.get("menuId") if isinstance(x, dict) else x
            if isinstance(mid, bool) or not isinstance(mid, (int, str)) or not str(mid).isdigit():
                return None
            ids.add(int(mid))
        return ids

    def user_menu_items(self, user_id: int, user_id_str: str) -> list[dict]:
        """The user's menus as userBindMenu wants them back ({menuId,userId,systemType[,parentNode]}). Raises DmsError when
        DMS answers in a shape we cannot rebuild: userBindMenu REPLACES the whole list (HAR: removing a menu = saving
        the list without it), so a write built on a half-understood read could wipe someone's permissions."""
        data = self.user_bind_menus(user_id_str)
        if data is None:
            raise DmsError(None, "cannot read the user's current menus; refusing to write")
        items = []
        for x in data:
            if not isinstance(x, dict) or x.get("menuId") is None or x.get("systemType") is None:
                raise DmsError(None, "unrecognised menu record from getUserBindMenu; refusing to write")
            it = {"menuId": int(x["menuId"]), "userId": int(x.get("userId") or user_id), "systemType": int(x["systemType"])}
            if x.get("parentNode") is not None:
                it["parentNode"] = int(x["parentNode"])
            items.append(it)
        return items

    def set_user_menus(self, user_id_str: str, items: list[dict]) -> None:
        """Save the user's COMPLETE menu list (replaces what is there; [] removes everything)."""
        self._call("POST", "/bas-baseapi/pc/user-info/userBindMenu",
                   json={"list": items, "userIdStr": user_id_str}, retry_limited=1)

    def bind_menus(self, user_id: int, user_id_str: str, system_type: int,
                   entries: list[tuple[int, int | None]]) -> None:
        """Add menus. entries = [(menuId, parentNode or None)], child first then ancestors (as the page does).
        Saves existing + new, because the endpoint replaces the whole list."""
        with self._menu_lock(user_id_str):
            items = self.user_menu_items(user_id, user_id_str)
            have = {i["menuId"] for i in items}
            for menu_id, parent in entries:
                if menu_id in have:
                    continue
                it = {"menuId": menu_id, "userId": user_id, "systemType": system_type}
                if parent is not None:
                    it["parentNode"] = parent
                items.append(it)
                have.add(menu_id)
            self.set_user_menus(user_id_str, items)

    def _menu_lock(self, user_id_str: str) -> threading.Lock:
        with self._cache_lock:
            return self._menu_locks.setdefault(user_id_str, threading.Lock())

    def _user_lock(self, user_id_str: str) -> threading.Lock:
        with self._cache_lock:
            return self._menu_locks.setdefault("u:" + user_id_str, threading.Lock())

    def unbind_menus(self, user_id: int, user_id_str: str, drop: set[int], ancestors: list[int]) -> int:
        """Remove menus `drop` (a node and its sub-menus); then, like the page, also drop each of `ancestors` (nearest
        first) that is left with no child. Everything else is saved unchanged. Returns how many menus were removed."""
        with self._menu_lock(user_id_str):
            items = self.user_menu_items(user_id, user_id_str)
            keep = [i for i in items if i["menuId"] not in drop]
            for a in ancestors:
                if not any(i.get("parentNode") == a for i in keep):
                    keep = [i for i in keep if i["menuId"] != a]
            self.set_user_menus(user_id_str, keep)
            return len(items) - len(keep)
