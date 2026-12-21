"""退回站点管理 · 下达重派指令：API（演示数据）+ 真实 DMS 的请求形状（与 HAR 一致）。"""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from dms_core import DmsAuthError, StaticTokenProvider
from ops_console.core.dms import ConsoleDmsClient, DmsGateway
from ops_console.features.redelivery.backend import DmsStock
from ops_console.features.redelivery.service import sop_warning
from ops_console.main import create_app

WB = "GFUS01000000010000"          # 演示数据：地址错误/不详，未下达指令
WB_DONE = "GFUS01000000010004"     # 演示数据：已是重派


@pytest.fixture()
def client():
    return TestClient(create_app("mock"))


def test_query_requires_waybill(client):
    assert client.get("/api/redelivery/stock").status_code == 400


def test_query_and_sop_warning(client):
    rows = client.get("/api/redelivery/stock", params={"waybills": f"{WB}\n{WB_DONE}"}).json()
    assert {r["waybill_no"] for r in rows} == {WB, WB_DONE}
    r = next(r for r in rows if r["waybill_no"] == WB)
    assert r["problem_name"] == "地址错误/不详" and r["command"] is None and "不可重派" in r["sop_warning"]


def test_give_redelivery_order_and_audit(client):
    rows = client.get("/api/redelivery/stock", params={"waybills": f"{WB},{WB_DONE}"}).json()
    ids = {r["waybill_no"]: r["id"] for r in rows}
    res = client.post("/api/redelivery/order", headers={"X-Operator": "it-1"},
                      json={"ids": [ids[WB], ids[WB_DONE]], "command": 2}).json()
    assert res == {ids[WB]: "成功", ids[WB_DONE]: "失败：已经是「重派」指令"}
    after = client.get("/api/redelivery/stock", params={"waybills": WB}).json()[0]
    assert after["command_name"] == "重派" and after["command_by"] == "it-1"
    last = client.get("/api/audit").json()[0]
    assert last["action"] == "give_order" and last["detail"]["command_name"] == "重派"


@pytest.mark.parametrize("body,code", [({"ids": ["1"], "command": 9}, 400), ({"ids": [], "command": 2}, 400),
                                        ({"ids": [str(i) for i in range(201)], "command": 2}, 400)])
def test_order_validation(client, body, code):
    assert client.post("/api/redelivery/order", json=body).status_code == code


def test_sop_warning_rules():
    assert sop_warning("地址错误/不详") and sop_warning("收件人拒收")
    assert sop_warning("无法进入") is None and sop_warning(None) is None


def _dms(handler):
    c = ConsoleDmsClient("https://x/prod-api", "tag", StaticTokenProvider("tok"), transport=httpx.MockTransport(handler),
                         rate_limit_wait_s=0, sleep=lambda s: None)
    return DmsStock(DmsGateway(c, True))


def test_dms_query_body_matches_har_and_pages():
    seen = []

    def handler(req):
        body = json.loads(req.content)
        seen.append((req.url.path, req.headers["authorization"], body))
        item = {"id": f"id{body['pageNum']}", "waybillNo": "GFUSTEST", "expressStatusName": "上架",
                "problemName": "地址错误/不详", "handleCommand": None, "stationName": "S", "transitCenterName": "C"}
        return httpx.Response(200, json={"code": 200, "msg": "success", "data": {"list": [item], "pages": 2}})

    rows = _dms(handler).list_stock(["GFUSTEST"])
    assert [r.id for r in rows] == ["id1", "id2"]                 # 翻页
    path, auth, body = seen[0]
    assert path == "/prod-api/ops/centerStore/findStockArticleWaybillList" and auth == "Bearer tok"
    assert body["noType"] == 1 and body["noList"] == ["GFUSTEST"] and body["timeType"] == 1
    assert body["pageNum"] == 1 and body["pageSize"] == 10 and body["beginTime"].endswith("00:00:00")


def test_dms_give_order_body_matches_har():
    seen = []

    def handler(req):
        seen.append((req.url.path, json.loads(req.content)))
        return httpx.Response(200, json={"code": 200, "msg": "success", "data": None})

    assert _dms(handler).give_order(["18491316"], 2, "it") == {"18491316": "成功"}
    assert seen == [("/prod-api/ops/centerStore/giveAnOrder", {"idList": ["18491316"], "command": 2})]


def test_dms_without_credentials_never_calls():
    calls = []
    c = ConsoleDmsClient("https://x/prod-api", "tag", StaticTokenProvider(""),
                         transport=httpx.MockTransport(lambda r: calls.append(r) or httpx.Response(200, json={"code": 200})))
    with pytest.raises(DmsAuthError):
        DmsStock(DmsGateway(c, has_auth=False)).give_order(["1"], 2, "it")
    assert calls == []


def test_cancel_order_mock_clears_the_command_and_audits(client):
    rows = client.get("/api/redelivery/stock", params={"waybills": f"{WB},{WB_DONE}"}).json()
    ids = {r["waybill_no"]: r["id"] for r in rows}
    res = client.post("/api/redelivery/cancel", headers={"X-Operator": "it-1"}, json={"ids": [ids[WB], ids[WB_DONE]]}).json()
    assert res == {ids[WB]: "失败：没有可撤回的指令", ids[WB_DONE]: "成功"}
    after = client.get("/api/redelivery/stock", params={"waybills": WB_DONE}).json()[0]
    assert after["command"] is None and after["command_name"] is None
    last = client.get("/api/audit").json()[0]
    assert last["action"] == "cancel_order" and last["operator"] == "it-1"


def test_cancel_order_validation(client):
    assert client.post("/api/redelivery/cancel", json={"ids": []}).status_code == 400
    assert client.post("/api/redelivery/cancel", json={"ids": [str(i) for i in range(201)]}).status_code == 400


def test_cancel_order_request_shape_matches_the_HAR():
    seen = []

    def handler(req):
        seen.append((req.method, req.url.path, json.loads(req.content)))
        return httpx.Response(200, json={"code": 200, "msg": "success", "data": None, "srcMsg": None})

    assert _dms(handler).cancel_order(["18798884"], "it") == {"18798884": "成功"}
    assert seen == [("POST", "/prod-api/ops/centerStore/cancelAnOrder", {"idList": ["18798884"]})]
