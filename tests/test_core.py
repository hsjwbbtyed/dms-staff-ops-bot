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


# ---- temp-worker provisioning -------------------------------------------------------
from app.provision import is_provision_request, parse_request, provision_card, resolve_menus  # noqa: E402

REQ = ('IT同事帮忙开一个DEN01 的虚拟号， 功能需要“站点签入”，“签到签退”，“退回站点”，'
       '“扫描查单”，“重派扫描” ，“上架” 谢谢。')


def test_parse_provision_request():
    assert is_provision_request(REQ)
    assert not is_provision_request("重置 2562778382")
    r = parse_request(REQ)
    assert r.station == "DEN01"
    assert r.permissions == ["站点签入", "签到签退", "退回站点", "扫描查单", "重派扫描", "上架"]
    assert parse_request("开号 den02 只要查单").permissions == ["扫描查单"]


def test_resolve_menus_marks_parents_half_checked():
    tree = [{"id": 1, "label": "入库", "children": [{"id": 2, "label": "站点签入"},
                                                    {"id": 3, "label": "集包签入"}]},
            {"id": 4, "label": "出库", "children": [{"id": 5, "label": "司机签到"},
                                                    {"id": 6, "label": "司机签退"}]},
            {"id": 7, "label": "查单"}]
    checked, half, missing = resolve_menus(tree, ["站点签入", "签到签退", "扫描查单", "上架"])
    assert sorted(checked) == [2, 5, 6, 7] and sorted(half) == [1, 4] and missing == ["上架"]


def test_provision_card_prefill():
    card = provision_card(parse_request(REQ, "5551234567"), "ou_1")
    form = card["elements"][1]
    by = {e["name"]: e for e in form["elements"]}
    assert by["org"]["default_value"] == "DEN01" and by["phone"]["default_value"] == "5551234567"
    assert len(by["perms"]["selected_values"]) == 6
    assert by["submit"]["value"] == {"act": "provision", "requester": "ou_1"}


def test_provision_dms_calls():
    calls = []

    def handler(req: httpx.Request):
        calls.append((req.method, req.url.path))
        if req.url.path.endswith("/dept/tree"):
            return httpx.Response(200, json={"code": 200, "data": [
                {"id": 9, "label": "Gofo", "children": [{"id": 10, "label": "DEN01"}]}]})
        return httpx.Response(200, json={"code": 200, "data": None})

    c = _client(handler)
    assert c.find_org_id("DEN01") == 10 and c.find_org_id("NOPE") is None
    c.create_temp_worker(name="n", phone="123", org_id=10, email="a@gofo.com")
    c.assign_menus("U", "站点PDA", [2], [1])
    assert [m for m, _ in calls[-2:]] == ["POST", "POST"]
