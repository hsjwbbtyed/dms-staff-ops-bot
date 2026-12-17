import json

import httpx
import pytest

from app.config import Config
from app.dms import DmsClient, DmsRateLimited, StaticTokenProvider
from app.security import RateLimiter, check_access, email_allowed, extract_phone


def test_extract_phone():
    assert extract_phone("@_user_1 重置 2562778382") == "2562778382"
    assert extract_phone("重置 256-277-8382 谢谢") == "2562778382"
    assert extract_phone("+1 (256) 277 8382") == "12562778382"
    assert extract_phone("@_user_1 你好") is None
    assert extract_phone("123") is None


def test_rate_limiter():
    rl = RateLimiter(2, 60)
    assert rl.allow("u", 0) and rl.allow("u", 1)
    assert not rl.allow("u", 2)
    assert rl.allow("u", 62)          # window slid
    assert rl.allow("other", 2)


def test_access():
    assert "chat_id" in check_access(Config(), "oc_1", "ou_1")
    cfg = Config(allowed_chat_ids=["oc_1"], allowed_open_ids=["ou_1"])
    assert check_access(cfg, "oc_1", "ou_1") is None
    assert check_access(cfg, "oc_2", "ou_1")
    assert check_access(cfg, "oc_1", "ou_2")


def test_email_domain():
    cfg = Config(allowed_email_domains=["gofo.com"])
    assert email_allowed(cfg, "a@GOFO.com")
    assert not email_allowed(cfg, "a@outlook.com")


def _client(handler):
    return DmsClient("https://x/prod-api", "tag", StaticTokenProvider("tok"),
                     transport=httpx.MockTransport(handler))


def test_search_and_reset():
    calls = []

    def handler(req: httpx.Request):
        calls.append((req.method, req.url.path))
        assert req.headers["auth-tag-x"] == "tag"
        assert req.headers["authorization"] == "Bearer tok"
        if req.url.path.endswith("/desensitize"):
            body = json.loads(req.content)
            assert body["userType"] == "01" and body["phoneNumber"] == "123"
            return httpx.Response(200, json={"code": 200, "data": {"records": [
                {"userIdStr": "ENC", "userNo": 1, "userName": "*** Hill", "phoneNumber": "123***",
                 "groupNames": "G", "postName": "Driver", "status": "0"}]}})
        return httpx.Response(200, json={"code": 200, "data": None})

    c = _client(handler)
    [s] = c.search_by_phone("123")
    assert s.user_id_str == "ENC" and s.user_no == "1"
    c.reset_and_send("ENC", "me@gofo.com")
    assert calls[-2:] == [("GET", "/prod-api/bas-baseapi/pc/user-info/resetPwd/ENC"),
                          ("POST", "/prod-api/bas-baseapi/pc/user-info/sendUserPwd")]


def test_rate_limited_from_dms():
    c = _client(lambda r: httpx.Response(200, json={"code": 1100020, "msg": "x"}))
    with pytest.raises(DmsRateLimited):
        c.reset_and_send("ENC", "me@gofo.com")
