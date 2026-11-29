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


def _m(i, name, kids=(), parent=0):
    return {"menuId": i, "menuName": name, "parentId": parent, "children": list(kids)}


# Shape of GET /base/menu/getTreeList/4 (站点PDA), trimmed.
TREE = [
    _m(16789, "入库", [_m(16790, "站点签入", parent=16789), _m(16816, "集包签入", parent=16789)]),
    _m(16788, "出库", [_m(16795, "司机签到", parent=16788), _m(16796, "司机签退", parent=16788)]),
    _m(16785, "查单", [_m(16797, "扫描查单", [_m(16811, "查看", parent=16797),
                                             _m(17629, "查看手机号", parent=16797)], 16785),
                       _m(16798, "扫库位号", parent=16785)]),
    _m(16786, "异常件", [_m(16800, "退回站点", [_m(18260, "退回且重派", parent=16800)], 16786),
                         _m(16801, "上架", parent=16786), _m(16984, "重派扫描", parent=16786)]),
]


def test_resolve_menus_matches_har_format():
    entries, missing = resolve_menus(TREE, ["站点签入", "签到签退", "扫描查单", "退回站点", "重派扫描", "上架"], 505417, 4)
    assert missing == []
    by = {e["menuId"]: e for e in entries}
    # leaves carry parentNode; nodes with children / top-level ones do not (as in the real request)
    assert by[16795] == {"menuId": 16795, "userId": 505417, "systemType": 4, "parentNode": 16788}
    assert by[16797] == {"menuId": 16797, "userId": 505417, "systemType": 4}
    assert by[16811]["parentNode"] == 16797 and by[18260]["parentNode"] == 16800
    assert 16785 in by and 16788 in by and 16789 in by and 16786 in by      # ancestors
    assert 16798 not in by and 16816 not in by                             # unrelated siblings
    assert entries[0]["menuId"] in (16789, 16788, 16785, 16786)           # parents first
    assert resolve_menus(TREE, ["站点签入"], 1, 4)[0][-1]["menuId"] == 16790


def test_resolve_menus_reports_missing():
    _, missing = resolve_menus([_m(1, "入库", [_m(2, "站点签入", parent=1)])], ["站点签入", "上架"], 1, 4)
    assert missing == ["上架"]


def test_provision_card_prefill():
    card = provision_card(parse_request(REQ, "5551234567"), "ou_1")
    by = {e["name"]: e for e in card["elements"][1]["elements"]}
    assert by["station"]["default_value"] == "DEN01" and by["phone"]["default_value"] == "5551234567"
    assert len(by["perms"]["selected_values"]) == 6 and by["dept"]["required"] is False
    assert by["submit"]["value"] == {"act": "provision", "requester": "ou_1"}


def test_provision_dms_calls():
    seen = {}

    def handler(req: httpx.Request):
        seen[req.url.path.split("prod-api")[-1]] = json.loads(req.content) if req.content else None
        p = req.url.path
        if p.endswith("/activeGroupTree/1"):
            return httpx.Response(200, json={"code": 200, "data": [{"groupId": 1, "groupName": "Gofo-Express", "type": 1, "childsNode": [
                {"groupId": 5000001, "groupName": "美西大区", "type": 7, "childsNode": [
                    {"groupId": 206, "groupName": "DEN01", "type": 3, "childsNode": [
                        {"groupId": 209, "groupName": "DEN-CBL", "type": 2, "childsNode": None}]}]}]}]})
        if p.endswith("/treeListV2"):
            return httpx.Response(200, json={"code": 200, "data": [{"deptId": 1, "deptName": "Root", "children": [
                {"deptId": 84, "deptName": "WE Team", "children": []}]}]})
        if "listGroupPostLessCurrWeight" in p:
            return httpx.Response(200, json={"code": 200, "data": [{"postId": 169, "postName": "PDA签到、签退、查单"}]})
        if p.endswith("/internalStaffInformalUserAdd"):
            return httpx.Response(200, json={"code": 200, "data": {"userId": "ENC", "type": "2"}})
        if p.endswith("/internalStaffUserPage/desensitize"):
            return httpx.Response(200, json={"code": 200, "data": {"records": [
                {"userId": 505417, "userIdStr": "ENC", "userNo": "505417", "userMold": "1"}]}})
        if p.endswith("/getMenuSystemType"):
            return httpx.Response(200, json={"code": 200, "data": [{"key": 4, "label": "站点PDA"}]})
        return httpx.Response(200, json={"code": 200, "data": None})

    c = _client(handler)
    assert c.find_group("den01") == (206, "美西大区") and c.find_group("NOPE") is None
    assert c.find_dept_id("WE Team") == 84 and c.find_post_id(206, "PDA签到、签退、查单") == 169
    assert c.create_temp_worker(user_no="000002", name="n", phone="123", dept_id=84, group_id=206,
                                post_id=169) == "ENC"
    assert seen["/bas-baseapi/pc/user-info/internalStaffInformalUserAdd"] == {
        "userNo": "000002", "userName": "n", "status": "0", "userMold": "1", "openLogin": 0,
        "userType": "00", "country": "US", "depts": [84], "phoneNumber": "123",
        "baseUserGroupsDTOList": [{"groupId": 206, "postList": [169]}]}
    [st] = c.find_internal_by_phone("123")
    assert st.user_id == 505417 and st.user_mold == "1"
    assert seen["/bas-baseapi/pc/user-info/internalStaffUserPage/desensitize"]["userType"] == "00"
    assert c.system_type("站点PDA") == 4
    c.bind_menus("ENC", [{"menuId": 1}])
    assert seen["/bas-baseapi/pc/user-info/userBindMenu"] == {"list": [{"menuId": 1}], "userIdStr": "ENC"}
