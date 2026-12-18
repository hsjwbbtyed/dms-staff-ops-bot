import json
from datetime import date

import httpx
import pytest

from apps.reassign import COMMAND_REASSIGN, ReassignError, reassign
from libs.dms_common import DmsClient

ROW = {"id": "18491316", "waybillNo": "GFUS01086560483073", "expressStatus": 601, "expressStatusName": "上架",
       "stationName": "DAY-YON", "transitCenterName": "DAY01", "storageNo": "DAY-1-1-1",
       "problemName": "地址错误/不详", "handleCommand": None, "handleCommandName": None}
TODAY = date(2026, 12, 18)


def make(rows_seq, calls):
    """rows_seq: list of row-lists returned by successive find calls."""
    finds = iter(rows_seq)

    def h(req):
        body = json.loads(req.content)
        calls.append((req.url.path, body))
        if req.url.path.endswith("/findStockArticleWaybillList"):
            return httpx.Response(200, json={"code": 200, "data": {"list": next(finds)}})
        return httpx.Response(200, json={"code": 200, "data": None})
    return DmsClient("tok", transport=httpx.MockTransport(h))


def test_dry_run_never_writes():
    calls = []
    out = reassign(make([[ROW]], calls), "GFUS01086560483073", today=TODAY)
    assert "预览" in out and "重派" in out
    assert all("giveAnOrder" not in p for p, _ in calls)
    _, body = calls[0]
    assert body["noList"] == ["GFUS01086560483073"] and body["beginTime"] == "2026-11-18 00:00:00"


def test_real_run_gives_command_and_verifies():
    calls = []
    after = dict(ROW, handleCommand=2, handleCommandName="重派")
    out = reassign(make([[ROW], [after]], calls), "GFUS01086560483073", dry_run=False, today=TODAY)
    assert out.startswith("已下发重派")
    give = [b for p, b in calls if p.endswith("/giveAnOrder")]
    assert give == [{"idList": ["18491316"], "command": COMMAND_REASSIGN}]


def test_not_verified_raises():
    with pytest.raises(ReassignError, match="回查"):
        reassign(make([[ROW], [ROW]], []), "GFUS01086560483073", dry_run=False, today=TODAY)


@pytest.mark.parametrize("rows,msg", [([], "没有找到"), ([ROW, dict(ROW, id="2")], "多条"),
                                      ([dict(ROW, handleCommand=2, handleCommandName="重派")], "已经是")])
def test_refusals_do_not_write(rows, msg):
    calls = []
    with pytest.raises(ReassignError, match=msg):
        reassign(make([rows], calls), "X", dry_run=False, today=TODAY)
    assert all("giveAnOrder" not in p for p, _ in calls)
