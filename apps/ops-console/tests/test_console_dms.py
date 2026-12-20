"""问题件关单的真实 DMS 后端：请求形状与 HAR 一致，且复用机器人的 DmsClient（鉴权头、401 续期、限流）。"""
import json

import httpx
import pytest

from app.core.dms import DmsAuthError, StaticTokenProvider
from ops_console.core.dms import ConsoleDmsClient, DmsGateway
from ops_console.features.problems.backend import DmsProblems


def make(handler, reasons=None, tmp_path=None):
    client = ConsoleDmsClient("https://x/prod-api", "tag", StaticTokenProvider("tok"), transport=httpx.MockTransport(handler),
                        rate_limit_wait_s=0, sleep=lambda s: None)
    f = None
    if reasons is not None:
        f = tmp_path / "r.json"
        f.write_text(json.dumps({"reasons": reasons}), encoding="utf-8")
    return DmsProblems(DmsGateway(client, True), str(f) if f else None)


def test_list_problems_maps_fields_and_sends_har_body():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={"code": 200, "data": {"pages": 1, "list": [
            {"id": 7, "waybillNo": "GFUSTEST", "createDate": "d", "status": 3,
             "i18nFields": {"numberCodeI18nName": "破损件", "subNumberCodeI18nName": "包装严重破损",
                            "statusI18nName": "处理中", "handleCommandI18nName": "请给指令"}}]}})

    [p] = make(handler).list_problems(["GFUSTEST"])
    assert (p.id, p.type_name, p.sub_type_name, p.status_name) == (7, "破损件", "包装严重破损", "处理中")
    req = seen[0]
    assert req.url.path == "/prod-api/epss/web/work/all/page" and req.url.params["pageSize"] == "50"
    assert req.headers["authorization"] == "Bearer tok" and req.headers["auth-tag-x"] == "tag"
    body = json.loads(req.content)
    assert body["orderNumberList"] == ["GFUSTEST"] and body["orderNumberType"] == 1 and body["sort"] == 4


def test_close_sends_har_body():
    seen = []

    def handler(req):
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={"code": 200, "msg": "操作成功", "data": None})

    assert make(handler).close_problems([98], "5001", "5103", "1") == {"98": "已提交"}
    assert seen == [{"ids": [98], "handleResultDetail": "5001", "handleResultDetailSub": "5103", "remark": "1"}]


def test_close_without_sub_omits_field():
    seen = []
    make(lambda r: seen.append(json.loads(r.content)) or httpx.Response(200, json={"code": 200})).close_problems([1], "X", None, "r")
    assert "handleResultDetailSub" not in seen[0]


def test_close_dms_error_marks_every_id_failed():
    out = make(lambda r: httpx.Response(200, json={"code": 500, "msg": "状态不允许"})).close_problems([1, 2], "X", None, "r")
    assert out == {"1": "失败：状态不允许", "2": "失败：状态不允许"}


def test_expired_token_raises_auth_error():
    with pytest.raises(DmsAuthError):
        make(lambda r: httpx.Response(200, json={"code": 401, "msg": "expired"})).close_problems([1], "X", None, "r")


def test_no_credentials_refuses_before_calling_dms():
    calls = []
    a = make(lambda r: calls.append(r) or httpx.Response(200, json={"code": 200}))
    a.gw.has_auth = False
    with pytest.raises(DmsAuthError):
        a.close_problems([1], "X", None, "r")
    assert calls == []


def test_service_blocks_reasons_without_dms_code(tmp_path):
    from ops_console.core.errors import BusinessError
    from ops_console.features.problems.models import CloseIn
    from ops_console.features.problems.service import ProblemService
    calls = []
    a = make(lambda r: calls.append(r) or httpx.Response(200, json={"code": 200}),
             reasons=[{"key": "other", "label": "其他", "code": None, "children": []}], tmp_path=tmp_path)
    with pytest.raises(BusinessError, match="编码尚未配置"):
        ProblemService(a).close(CloseIn(ids=[1], reason="other", remark="r"), "t", "test")
    assert calls == []                                  # 没配编码，绝不打到 DMS


# ---- 关单默认值（来自 关单.har：错误登记 5001 + 异常件上报错误 5103，备注 1）与真实字典文件
def test_the_shipped_dictionary_has_the_two_confirmed_codes_and_nothing_guessed():
    import json
    from pathlib import Path
    d = json.loads((Path(__file__).resolve().parents[1] / "data" / "close_reasons.json").read_text(encoding="utf-8"))
    flat = {(r["key"], None): r["code"] for r in d["reasons"]}
    flat.update({(r["key"], c["key"]): c["code"] for r in d["reasons"] for c in r["children"]})
    assert flat[("err-register", None)] == "5001" and flat[("err-register", "wrong-report")] == "5103"
    assert [k for k, v in flat.items() if v] == [("err-register", None), ("err-register", "wrong-report")]    # 其余没拿到的不猜
    assert d["defaults"] == {"reason": "err-register", "sub_reason": "wrong-report", "remark": "1"}


def test_one_click_close_sends_exactly_the_har_body(tmp_path):
    import shutil
    from pathlib import Path
    from ops_console.features.problems.models import CloseIn
    from ops_console.features.problems.service import ProblemService
    seen = []

    def handler(req):
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={"success": 1, "code": 200, "msg": "操作成功", "data": None})

    client = ConsoleDmsClient("https://x/prod-api", "tag", StaticTokenProvider("tok"), transport=httpx.MockTransport(handler),
                              rate_limit_wait_s=0, sleep=lambda s: None)
    shipped = Path(__file__).resolve().parents[1] / "data" / "close_reasons.json"
    svc = ProblemService(DmsProblems(DmsGateway(client, True), str(shipped)))
    d = svc.defaults()
    assert d == {"reason": "err-register", "sub_reason": "wrong-report", "remark": "1", "label": "错误登记 / 异常件上报错误", "ready": True}
    out = svc.close(CloseIn(ids=[93681901, 93681902], reason=d["reason"], sub_reason=d["sub_reason"], remark=d["remark"]), "it", "ui")
    assert out == {"93681901": "已提交", "93681902": "已提交"}
    assert seen == [{"ids": [93681901, 93681902], "handleResultDetail": "5001", "handleResultDetailSub": "5103", "remark": "1"}]
    # 编码没拿到的选项照旧拦住，一次请求都不发
    import pytest
    from ops_console.core.errors import BusinessError
    with pytest.raises(BusinessError, match="编码尚未配置"):
        svc.close(CloseIn(ids=[1], reason="err-register", sub_reason="wrong-type", remark="1"), "it", "ui")
    assert len(seen) == 1
