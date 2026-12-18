"""Minimal DMS HTTP client (read-only helpers live in tasks.py).

Headers copied from real HAR captures: static `auth-tag-x`, `lang`, `User-Time-Zone`.
Token header is ASSUMED `Authorization: Bearer` (Chrome strips it from HARs) - verify live.
"""
from __future__ import annotations

import httpx

BASE_URL = "https://dms.gofoexpress.com/prod-api"


class DmsError(Exception):
    def __init__(self, code, msg=""):
        super().__init__(f"DMS error code={code} msg={msg}")
        self.code, self.msg = code, msg


class DmsAuthError(DmsError):
    pass


class DmsClient:
    def __init__(self, token: str, auth_tag: str = "unauthorized", base_url: str = BASE_URL,
                 transport: httpx.BaseTransport | None = None):
        self._http = httpx.Client(
            base_url=base_url, timeout=20, transport=transport,
            headers={"auth-tag-x": auth_tag, "lang": "zh", "User-Time-Zone": "America/New_York",
                     "X-Requested-With": "XMLHttpRequest", "Authorization": f"Bearer {token}"})

    def post(self, path: str, json: dict, params: dict | None = None) -> dict:
        resp = self._http.post(path, json=json, params=params)
        resp.raise_for_status()
        body = resp.json()
        code = body.get("code")
        if code == 200:
            return body
        if code == 401:
            raise DmsAuthError(code, body.get("msg", ""))
        raise DmsError(code, body.get("msg", ""))
