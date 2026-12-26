"""运单轨迹：API（演示数据）+ 真实 DMS 的请求形状 / 解析（结构与 HAR「运单轨迹_查询_log.har」一致，数据是合成的）。"""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from dms_core import StaticTokenProvider
from ops_console.core.dms import ConsoleDmsClient, DmsGateway
from ops_console.features.track.backend import DmsTrack
from ops_console.main import create_app

WB, WB2 = "GFUS01000000020001", "GFUS01000000020002"


@pytest.fixture()
def client():
    return TestClient(create_app("mock"))


def test_query_needs_a_waybill_and_has_a_limit(client):
    assert client.get("/api/track").status_code == 400
    assert client.get("/api/track", params={"waybills": ",".join(f"GFUS{i:014d}" for i in range(21))}).status_code == 400


def test_query_returns_events_newest_first_and_marks_unknown_waybills(client):
    rows = client.get("/api/track", params={"waybills": f"{WB} GFUS99999999999999"}).json()
    a, b = rows
    assert a["found"] and a["events"][0]["code"] == "208" and a["events"][0]["public"] == "Out for Delivery" and a["summary"]["派送方"]
    assert b["found"] is False and "没有查到" in b["note"]


def _dms(handler):
    c = ConsoleDmsClient("https://x/prod-api", "tag", StaticTokenProvider("tok"), transport=httpx.MockTransport(handler),
                         rate_limit_wait_s=0, sleep=lambda s: None)
    return DmsTrack(DmsGateway(c, True))


def test_request_shapes_and_parsing_match_the_HAR():
    seen = []

    def handler(req):
        body = json.loads(req.content)
        seen.append((req.url.path, body))
        if req.url.path.endswith("/waybill/track/list/private"):
            return httpx.Response(200, json={"msg": "操作成功", "code": 200, "data": [{"waybill": {"waybillNo": WB}, "list": [
                {"order_no": WB, "operationTime": "10:00:00 星期一, 14/12/2026", "location": "DEMO01", "operation_move": "208",
                 "es_context": "out", "pub_es_context": "Out for Delivery", "create_by_name": "x"}], "falseSignature": ""}]})
        return httpx.Response(200, json={"code": 200, "status": 1, "data": {"list": [
            {"waybillNo": WB, "delivery": "DEMO-DSP", "deptName": "DEMO01", "toName": "PRIVATE NAME", "toPhone": "1", "toStreet": "x"}]}})

    be = _dms(handler)
    tr = be.tracks([WB])
    assert tr[WB][0].code == "208" and tr[WB][0].public == "Out for Delivery"
    sm = be.summaries([WB])[WB][0]
    assert sm == {"派送方": "DEMO-DSP", "站点": "DEMO01"}                      # 不带收件人姓名 / 电话 / 地址
    paths = {p: b for p, b in seen}
    assert paths["/prod-api/waybill/track/list/private"] == {"orderNos": [WB], "queryType": "1", "delStatus": "0"}
    m = paths["/prod-api/omswaybill-admin/web/waybill/delivery/maskList"]
    assert m["waybillNo"] == WB and m["pageNum"] == 1 and m["pageSize"] == 10 and m["expressStatusList"] == []


def test_a_failing_summary_does_not_hide_the_track():
    def handler(req):
        if req.url.path.endswith("/waybill/track/list/private"):
            return httpx.Response(200, json={"code": 200, "data": [{"waybill": {"waybillNo": WB}, "list": [{"operationTime": "t", "operation_move": "1"}]}]})
        return httpx.Response(500, text="boom")

    from ops_console.features.track.service import TrackService
    r = TrackService(_dms(handler)).query([WB])[0]
    assert r.found and len(r.events) == 1 and r.summary == {} and "概要取不到" in r.note
