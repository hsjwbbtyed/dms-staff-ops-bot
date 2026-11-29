import json

import httpx
import pytest

from app.bot import StaffOpsBot
from app.config import Config, FeatureCfg
from app.core.audit import Audit
from app.core.dms import DmsClient, StaticTokenProvider
from app.core.outcome import DONE, DRY, ESCALATE, INVALID, Ctx
from app.features.provision import (ProvisionService, is_provision_request, parse_request,
                                    provision_card, resolve_menus)
from app.router import PROVISION, route
from tests.helpers import FakeLark

REQ = ('IT同事帮忙开一个DEN01 的虚拟号， 功能需要“站点签入”，“签到签退”，“退回站点”，'
       '“扫描查单”，“重派扫描” ，“上架” 谢谢。')
CTX = Ctx("ou_1", "oc_1", "om_1")
ALL = ["站点签入", "签到签退", "退回站点", "扫描查单", "重派扫描", "上架"]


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


def test_parse_and_route():
    assert is_provision_request(REQ) and not is_provision_request("重置 7725550001")
    r = parse_request(REQ)
    assert r.station == "DEN01" and r.permissions == ALL
    assert parse_request("开号 den02 只要查单").permissions == ["扫描查单"]
    rt = route("@_user_1 " + REQ)
    assert rt.feature == PROVISION and rt.phone is None and "DEN01" in rt.text
    assert route("@_user_1 重置 7725550001").feature != PROVISION     # existing routes unchanged


def test_resolve_menus_matches_har_format():
    entries, missing = resolve_menus(TREE, ALL, 505417, 4)
    assert missing == []
    by = {e["menuId"]: e for e in entries}
    assert by[16795] == {"menuId": 16795, "userId": 505417, "systemType": 4, "parentNode": 16788}
    assert by[16797] == {"menuId": 16797, "userId": 505417, "systemType": 4}   # has children -> no parentNode
    assert by[16811]["parentNode"] == 16797 and by[18260]["parentNode"] == 16800
    assert {16785, 16788, 16789, 16786} <= set(by)                              # ancestors
    assert 16798 not in by and 16816 not in by                                  # unrelated siblings
    assert resolve_menus(TREE, ["站点签入", "上架"], 1, 4)[1] == []
    assert resolve_menus([_m(1, "入库", [_m(2, "站点签入", parent=1)])], ["站点签入", "上架"], 1, 4)[1] == ["上架"]


def test_card_prefill():
    card = provision_card(parse_request(REQ, "7725550001"), CTX)
    by = {e["name"]: e for e in card["elements"][1]["elements"]}
    assert by["station"]["default_value"] == "DEN01" and by["phone"]["default_value"] == "7725550001"
    assert len(by["perms"]["selected_values"]) == 6 and by["dept"]["required"] is False
    assert by["submit"]["value"] == {"act": "provision", "requester": "ou_1"}


class ProvDms:
    """Stateful fake of the provisioning endpoints (shapes taken from a real HAR)."""

    def __init__(self, existing=False):
        self.existing, self.created, self.bound, self.sent = existing, [], [], []

    def handler(self, req: httpx.Request):
        p = req.url.path
        body = json.loads(req.content) if req.content else None
        ok = lambda data: httpx.Response(200, json={"code": 200, "data": data})   # noqa: E731
        if p.endswith("/activeGroupTree/1"):
            return ok([{"groupId": 1, "groupName": "Gofo-Express", "type": 1, "childsNode": [
                {"groupId": 5000001, "groupName": "美西大区", "type": 7, "childsNode": [
                    {"groupId": 206, "groupName": "DEN01", "type": 3, "childsNode": [
                        {"groupId": 209, "groupName": "DEN-CBL", "type": 2, "childsNode": None}]}]}]}])
        if p.endswith("/treeListV2"):
            return ok([{"deptId": 1, "deptName": "Root", "children": [{"deptId": 84, "deptName": "WE Team", "children": []}]}])
        if "listGroupPostLessCurrWeight" in p:
            return ok([{"postId": 169, "postName": "PDA签到、签退、查单"}])
        if p.endswith("/getUserNo"):
            return ok("000002")
        if p.endswith("/internalStaffInformalUserAdd"):
            self.created.append(body)
            self.existing = True
            return ok({"userId": "ENC", "type": "2"})
        if p.endswith("/internalStaffUserPage/desensitize"):
            recs = [{"userId": 505417, "userIdStr": "ENC", "userNo": "505417", "userMold": "1"}] if self.existing else []
            return ok({"records": recs})
        if p.endswith("/getMenuSystemType"):
            return ok([{"key": 4, "label": "站点PDA"}])
        if p.endswith("/getTreeList/4"):
            return ok(TREE)
        if p.endswith("/userBindMenu"):
            self.bound.append(body)
            return ok(None)
        if p.endswith("/sendUserPwd"):
            self.sent.append(body)
            return ok(None)
        return httpx.Response(404)

    def service(self, tmp_path, dry=False, email=("me@gofo.com", "")):
        dms = DmsClient("https://x/prod-api", "tag", StaticTokenProvider("t"),
                        transport=httpx.MockTransport(self.handler))
        return ProvisionService(dms, Audit(str(tmp_path / "a.db")), dry_run=dry, requester_email=lambda ctx: email)


FORM = {"name": "DEN01 Virtual", "phone": "7725550001", "station": "DEN01", "dept": "", "perms": ALL}


def test_full_flow_matches_har(tmp_path):
    fake = ProvDms()
    out = fake.service(tmp_path).execute(FORM, CTX)
    assert out.kind == DONE and "工号 505417" in out.text and "me***@gofo.com" in out.text
    assert fake.created == [{
        "userNo": "000002", "userName": "DEN01 Virtual", "status": "0", "userMold": "1", "openLogin": 0,
        "userType": "00", "country": "US", "depts": [84], "phoneNumber": "7725550001",
        "baseUserGroupsDTOList": [{"groupId": 206, "postList": [169]}]}]
    [bind] = fake.bound
    assert bind["userIdStr"] == "ENC" and all(e["userId"] == 505417 and e["systemType"] == 4 for e in bind["list"])
    assert fake.sent == [{"email": "me@gofo.com", "userId": "ENC"}]


def test_dry_run_writes_nothing(tmp_path):
    fake = ProvDms()
    out = fake.service(tmp_path, dry=True).execute(FORM, CTX)
    assert out.kind == DRY and "试运行" in out.text
    assert fake.created == [] and fake.bound == [] and fake.sent == []


def test_duplicate_phone_not_created(tmp_path):
    fake = ProvDms(existing=True)
    out = fake.service(tmp_path).execute(FORM, CTX)
    assert "已存在" in out.text and fake.created == []


def test_guards(tmp_path):
    fake = ProvDms()
    svc = fake.service(tmp_path)
    assert svc.execute(dict(FORM, phone="123"), CTX).kind == INVALID
    assert svc.execute(dict(FORM, station="NOPE01"), CTX).kind == INVALID
    assert svc.execute(dict(FORM, perms=[]), CTX).kind == INVALID
    bad = fake.service(tmp_path, email=("", "读取不到提问人的飞书工号"))
    assert bad.execute(FORM, CTX).kind == ESCALATE and fake.created == []


def test_bot_sends_prefilled_card_and_submit(tmp_path):
    fake = ProvDms()
    cfg = Config(provision=FeatureCfg(True, False, ["oc_1"], []), reset_email_domains=["gofo.com"])
    lark = FakeLark()
    b = StaffOpsBot(cfg, DmsClient("https://x/prod-api", "tag", StaticTokenProvider("t"),
                                   transport=httpx.MockTransport(fake.handler)),
                    Audit(str(tmp_path / "a.db")), lark)
    b.provision.requester_email = lambda ctx: ("me@gofo.com", "")
    b._handle(CTX, "@_user_1 " + REQ)
    (msg_type, card), = lark.sent
    assert msg_type == "interactive" and card["header"]["title"]["content"].startswith("新增临时工")
    assert fake.created == []                                   # nothing before the submit
    b._do_provision("oc_1", "card1", "ou_1", FORM)
    assert len(fake.created) == 1 and "已创建临时工" in lark.sent[-1][1]["text"]
