"""控制台 API（演示数据）：派送任务、问题件关单、审计。"""
import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client():
    from ops_console.main import create_app
    return TestClient(create_app("mock"))  # 每个用例一份新的演示数据


def test_task_edit_and_actions(client):
    rows = client.get("/api/tasks").json()
    first = rows[0]["code"]
    assert client.post(f"/api/tasks/{first}/edit", json={"new_dispatcher": "NOPE"}).status_code == 400
    assert client.post(f"/api/tasks/{first}/edit", json={"new_dispatcher": "CNO-self"}).json()["dispatcher"] == "CNO-self"
    assert client.post("/api/tasks/actions/confirm", json={"ids": [first]}).json()[first].startswith("成功")
    assert client.post("/api/tasks/actions/push", json={"ids": [first]}).json()[first].startswith("成功")
    assert client.post(f"/api/tasks/{first}/edit", json={"new_dispatcher": "CNO-PRG"}).status_code == 400   # 已推送不能改


def test_close_reasons_match_dms_dialog(client):
    rs = {r["label"]: [c["label"] for c in r["children"]] for r in client.get("/api/close-reasons").json()}
    assert rs == {"错误登记": ["证据不足/无证据", "问题件类型错误", "异常件上报错误"],
                  "路线规划错误": ["解析错误", "打点错误"],
                  "非虚假签收": ["POD合规", "重派有效", "客户确认收件"],
                  "问题无法解决": [], "其他": []}


@pytest.mark.parametrize("body,msg", [
    ({"ids": [90007], "reason": "err-register", "remark": "x"}, "二级分类"),            # 有二级却没选
    ({"ids": [90007], "reason": "other", "sub_reason": "pod-ok", "remark": "x"}, "没有二级"),
    ({"ids": [90007], "reason": "other", "remark": "   "}, "备注"),                    # 备注必填
    ({"ids": [90007], "reason": "other", "remark": "a" * 301}, "300"),
    ({"ids": [90007], "reason": "nope", "remark": "x"}, "有效"),
    ({"ids": [], "reason": "other", "remark": "x"}, "选择"),
])
def test_close_validation(client, body, msg):
    r = client.post("/api/problems/close", json=body)
    assert r.status_code == 400 and msg in r.json()["detail"]


def test_close_ok_and_audited(client):
    r = client.post("/api/problems/close", headers={"X-Operator": "it-1", "X-Source": "ui"},
                    json={"ids": [90007, 90005], "reason": "route-plan", "sub_reason": "pin-error", "remark": "1"})
    assert r.json() == {"90007": "成功", "90005": "已完结，无需操作"}
    last = client.get("/api/audit").json()[0]
    assert last["action"] == "close_problem" and last["operator"] == "it-1"
    assert last["detail"] == {"reason": "route-plan", "sub_reason": "pin-error", "remark": "1", "skipped_already_closed": ["90005"]}


def test_nav_follows_dms_hierarchy(client):
    nav = client.get("/api/nav").json()
    ops = next(n for n in nav if n["code"] == "gofo-ops")
    leaf = ops["children"][0]["children"][0]["children"][0]
    assert leaf["feature"] == "redelivery" and leaf["implemented"]
    assert leaf["dms_route"] == "/gofo-ops/StationScanning/centerReturn/ReturnSiteManage"
    site = next(n for n in nav if n["code"] == "gofo-site")
    leaves = {}

    def walk(ns):
        for n in ns:
            walk(n["children"]) if "children" in n else leaves.setdefault(n["feature"], n)
    walk(site["children"])
    assert leaves["site-dashboard"]["implemented"] is False      # 占位
    assert leaves["tasks"]["dms_route"] == ""                    # 路由未确认的不假装


def test_close_defaults_endpoint(client):
    assert client.get("/api/close-defaults").json() == {
        "reason": "err-register", "sub_reason": "wrong-report", "remark": "1", "label": "错误登记 / 异常件上报错误", "ready": True}
