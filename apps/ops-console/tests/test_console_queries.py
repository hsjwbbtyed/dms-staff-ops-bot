"""批量查询：粘贴格式、分批、时间范围、默认首页。"""
import json
import re

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.dms import StaticTokenProvider
from ops_console.core.dms import ConsoleDmsClient, DmsGateway
from ops_console.core.parse import chunks, parse_waybills
from ops_console.features.problems.backend import DmsProblems
from ops_console.features.redelivery.backend import DmsStock
from ops_console.main import create_app


def test_parse_waybills_accepts_every_way_people_paste():
    text = "GF1\tGF2\r\nGF3，GF4、GF5;GF6；GF7  GF8\n\nGF1\n"
    assert parse_waybills(text) == ["GF1", "GF2", "GF3", "GF4", "GF5", "GF6", "GF7", "GF8"]          # 制表符、CRLF、中英文标点，去重保序
    assert parse_waybills(None) == [] and parse_waybills("  \n ") == []
    assert [len(c) for c in chunks(list("x" * 120), 50)] == [50, 50, 20]


def _gw(handler):
    return DmsGateway(ConsoleDmsClient("https://x/prod-api", "tag", StaticTokenProvider("t"), transport=httpx.MockTransport(handler),
                                       rate_limit_wait_s=0, sleep=lambda s: None), True)


def test_problem_query_is_sent_in_batches_of_50_and_merged():
    seen = []

    def handler(req):
        body = json.loads(req.content)
        seen.append(body)
        rows = [{"id": int(re.sub(r"\D", "", w)), "waybillNo": w, "numberCode": "1", "status": 3,
                 "i18nFields": {"statusI18nName": "处理中", "numberCodeI18nName": "破损件"}} for w in body["orderNumberList"]]
        return httpx.Response(200, json={"code": 200, "data": {"list": rows, "pages": 1}})

    nos = [f"GF{i:04d}" for i in range(120)]
    out = DmsProblems(_gw(handler)).list_problems(nos, None, 90)
    assert [len(b["orderNumberList"]) for b in seen] == [50, 50, 20]
    assert [x.waybill_no for x in out] == nos                                   # 都回来了，没有被截断
    import datetime
    assert seen[0]["beginTime"].startswith(str(datetime.date.today() - datetime.timedelta(days=90)))     # 时间范围可调


def test_stock_query_is_batched_too_and_deduplicated():
    seen = []

    def handler(req):
        body = json.loads(req.content)
        seen.append(body["noList"])
        return httpx.Response(200, json={"code": 200, "data": {"pages": 1, "list": [
            {"id": 1, "waybillNo": "GFX", "expressStatusName": "上架"}]}})                    # 每批都回同一条：只留一条

    out = DmsStock(_gw(handler)).list_stock([f"GF{i}" for i in range(75)], 30)
    assert [len(s) for s in seen] == [50, 25] and len(out) == 1


@pytest.fixture()
def client():
    return TestClient(create_app("mock"))


def test_api_accepts_tabs_and_chinese_commas_and_a_time_range(client):
    r = client.get("/api/problems", params={"waybills": "GFUS01000000000007\tGFUS01000000000006，GFUS01000000000005", "days": 90})
    assert r.status_code == 200 and {x["waybill_no"] for x in r.json()} == {"GFUS01000000000007", "GFUS01000000000006", "GFUS01000000000005"}
    assert client.get("/api/problems", params={"days": 99999}).status_code == 200        # 超范围的天数被收敛到 1 年，不报错
    rows = client.get("/api/redelivery/stock", params={"waybills": "GFUS01000000010000\tGFUS01000000010001", "days": 7}).json()
    assert len(rows) == 2


def test_the_site_opens_on_the_bulk_close_page(client):
    def leaves(ns):
        for n in ns:
            yield from leaves(n["children"]) if "children" in n else [n]
    defaults = [l["feature"] for l in leaves(client.get("/api/nav").json()) if l.get("default")]
    assert defaults == ["problems"]


def test_health_endpoint_for_the_update_script(client):
    assert client.get("/api/health").json() == {"ok": True, "adapter": "mock"}
