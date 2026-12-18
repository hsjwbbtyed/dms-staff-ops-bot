import json
from datetime import date

import httpx
import pytest

from libs.dms_common import DmsAuthError, DmsClient
from apps.task_list import format_tasks, list_tasks_by_waybill, task_logs

ROW = {"taskNo": "TASK2026121720155", "parentTaskNo": "TASK2026121618474", "taskStatus": 5,
       "taskStatusName": "待确认", "planStatusName": "规划完成", "waybillCount": 229, "receivedCount": 0,
       "unclaimedCount": 229, "areaName": "OMA01-030", "delivery": "OMA-HYL", "driverName": "Cindy",
       "transferCenter": "OMA01", "updateByName": "颜", "updateByTime": "12/17/2026 21:18:40"}


def client(handler):
    return DmsClient("tok", transport=httpx.MockTransport(handler))


def test_list_and_logs():
    seen = []

    def h(req):
        seen.append(req)
        assert req.headers["authorization"] == "Bearer tok" and req.headers["auth-tag-x"] == "unauthorized"
        body = json.loads(req.content)
        if "hubAssignTaskLog" in req.url.path:
            assert body == {"operationTimeStr": "2026-12-18", "taskNoList": ["TASK2026121720155"]}
            return httpx.Response(200, json={"code": 200, "rows": [
                {"taskNo": "TASK2026121720155", "operationType": "撤销", "content": "撤销任务",
                 "createByName": "颜", "createTime": "12/17/2026 21:18:40"}]})
        assert body["numberType"] == "1" and body["waybillNoStr"] == "GFUS01088469110532"
        assert "transferCenterIdSet" not in body and req.url.params["pageSize"] == "50"
        return httpx.Response(200, json={"code": 200, "total": 1, "rows": [ROW]})

    c = client(h)
    tasks = list_tasks_by_waybill(c, " GFUS01088469110532 ")
    assert tasks[0].status_name == "待确认" and tasks[0].waybill_count == 229
    logs = task_logs(c, [t.task_no for t in tasks], date(2026, 12, 18))
    text = format_tasks(tasks, logs)
    assert "TASK2026121720155" in text and "撤销" in text


def test_empty():
    c = client(lambda r: httpx.Response(200, json={"code": 200, "rows": []}))
    assert list_tasks_by_waybill(c, "X") == []
    assert task_logs(c, [], date.today()) == []
    assert "没有找到" in format_tasks([])


def test_auth_error():
    c = client(lambda r: httpx.Response(200, json={"code": 401, "msg": "Authentication failed"}))
    with pytest.raises(DmsAuthError):
        list_tasks_by_waybill(c, "X")
