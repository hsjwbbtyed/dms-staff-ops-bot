"""手机号 / 账号号码不限位数：劳务工的账号是手输的，会是 11、12、15 位。机器人按用户写的号码原样检索、操作，
不再因为位数拒绝；只有完全没有数字才算没写号码。6 位纯数字仍是员工工号（两种号码必须分得开），不在拒绝之列。"""
import json

import httpx
import pytest

from app.core.dms import DmsClient, StaticTokenProvider, same_phone
from app.core.security import MIN_PHONE_DIGITS, extract_phone_digits, looks_like_phone, validate_phone
from app.router import GRANT, STATUS, route

LONG = ["20250000001", "202500000011", "202500000011234", "12345678901", "12345678901234567890"]


@pytest.mark.parametrize("n", LONG)
def test_any_length_is_accepted_and_kept_exactly_as_typed(n):
    assert validate_phone(n) == (n, "")
    assert looks_like_phone(n)
    assert extract_phone_digits(f"重置 {n} 谢谢") == n


def test_a_very_long_number_is_not_cut_off():
    n = "9" * 30
    assert extract_phone_digits(f"查 {n}") == n and validate_phone(n)[0] == n


def test_only_a_message_without_any_digit_is_refused():
    assert validate_phone("")[0] is None and validate_phone("abc")[0] is None
    assert "没有识别到手机号" in validate_phone("abc")[1] and "位" not in validate_phone("abc")[1]


def test_six_digit_employee_numbers_are_still_employee_numbers():
    assert not looks_like_phone("512951") and MIN_PHONE_DIGITS == 10
    assert route("@_user_1 reset 512951").job == "512951"
    assert route("@_user_1 离职 502423").job == "502423"
    assert route("@_user_1 查 700001").job == "700001"


@pytest.mark.parametrize("a,b,same", [
    ("7725550001", "7725550001", True), ("772-555-0001", "(772) 555 0001", True),
    ("17725550001", "7725550001", True), ("+1 772 555 0001", "7725550001", True),     # a plain 10-digit number tolerates a prefix
    ("20250000001", "20250000001", True), ("202500000011234", "202500000011234", True),
    ("20250000001", "30250000001", False),         # 11 digits: compared whole, not by the last 10 (used to match wrongly)
    ("202500000011234", "902500000011234", False),
    ("7725550001", "7725550002", False), ("", "7725550001", False), ("772***0001", "7725550001", False),
])
def test_same_phone(a, b, same):
    assert same_phone(a, b) is same


@pytest.mark.parametrize("text,feature", [
    ("@_user_1 重置 {n}", "reset_pwd"), ("@_user_1 离职 {n}", STATUS), ("@_user_1 查 {n}", "query"),
    ("@_user_1 {n} 改手机号 7725550001", "change_phone"), ("@_user_1 添加 {n} DFW01-KLE driver", "fleet_add"),
    ("@_user_1 {n} 转到 IAH-TOS", "fleet_swap"), ("@_user_1 {n} 开启多人派送", "multi_delivery"),
    ("@_user_1 加权限 {n} 站点PDA 站点签入", GRANT), ("@_user_1 撤回 {n}", "undo")])
@pytest.mark.parametrize("n", LONG)
def test_every_feature_routes_a_number_of_any_length(text, feature, n):
    r = route(text.format(n=n))
    assert r is not None and r.feature == feature
    assert n in (r.phone, *r.phones)                       # carried through exactly as typed


def test_a_leading_1_is_not_rewritten_and_a_us_number_written_twice_is_one():
    assert route("@_user_1 重置 17725550001").phone == "17725550001"
    assert route("@_user_1 添加 12345678901 DFW01-KLE driver").phones == ("12345678901",)
    assert route("@_user_1 加权限 站点PDA 站点签入 7725550001 17725550001").phones == ("7725550001",)
    r = route("@_user_1 开除 7725550001, 17725550001")             # one person, not a two-person card
    assert r.feature == STATUS and r.phone == "7725550001" and r.targets == ()


def test_several_long_numbers_in_one_command():
    r = route("@_user_1 加权限 站点PDA 站点签入 20250000001 202500000099999 7725550001")
    assert r.phones == ("20250000001", "202500000099999", "7725550001")
    r = route("@_user_1 开除 20250000001, 202500000011234")
    assert [t[1] for t in r.targets] == ["20250000001", "202500000011234"]


# ---------------------------------------------------------------- DMS search: the number is sent as typed
def _client(handler):
    return DmsClient("https://x/prod-api", "tag", StaticTokenProvider("t"), transport=httpx.MockTransport(handler))


def _recs(phone):
    return [{"userIdStr": "E1", "userNo": "9", "userName": "A", "phoneNumber": phone, "groupNames": "G", "postName": "Driver", "status": "0"}]


def _searcher(stored: set):
    sent = []

    def handler(req):
        body = json.loads(req.content)
        sent.append(body["phoneNumber"])
        hit = body["phoneNumber"] in stored
        return httpx.Response(200, json={"code": 200, "data": {"records": _recs(body["phoneNumber"]) if hit else []}})
    return handler, sent


@pytest.mark.parametrize("n", ["20250000001", "202500000011234", "12345678901"])
def test_a_hand_typed_number_is_searched_exactly_as_typed(n):
    handler, sent = _searcher({n})
    assert [s.phone for s in _client(handler).search_external_by_phone(n)] != [] and sent == [n]
    handler, sent = _searcher({n})
    assert _client(handler).search_internal_by_phone(n) != [] and sent == [n]


def test_us_one_plus_ten_is_retried_without_the_one_only_when_the_typed_form_finds_nothing():
    handler, sent = _searcher({"7725550001"})
    assert _client(handler).search_external_by_phone("17725550001") and sent == ["17725550001", "7725550001"]
    handler, sent = _searcher({"17725550001"})                    # a real 11-digit account that starts with 1: found first time
    assert _client(handler).search_external_by_phone("17725550001") and sent == ["17725550001"]
    handler, sent = _searcher(set())
    assert _client(handler).search_external_by_phone("20250000001") == [] and sent == ["20250000001"]   # nothing to strip: one try
    handler, sent = _searcher({"7725550001"})
    assert _client(handler).search_internal_by_phone("17725550001") and sent == ["17725550001", "7725550001"]
