from app.router import RESET, STATUS, route


def test_status_routes():
    r = route("@_user_1 离职 772-555-0001")
    assert (r.feature, r.status, r.phone, r.dry) == (STATUS, "1", "7725550001", False)
    assert route("@_user_1 在职 7725550001 dry").dry
    assert route("@_user_1 复职 7725550001 试运行").status == "0"


def test_reset_routes():
    r = route("@_user_1 重置 7725550001")
    assert (r.feature, r.phone, r.kind_hint) == (RESET, "7725550001", None)
    assert route("@_user_1 重置 内部 7725550001").kind_hint == "internal"
    assert route("@_user_1 重置外部 7725550001").kind_hint == "external"


def test_ambiguous_or_unknown_is_none():
    assert route("@_user_1 离职 在职 7725550001") is None
    assert route("@_user_1 重置 离职 7725550001") is None
    assert route("@_user_1 你好") is None


def test_missing_phone_still_routes():
    assert route("@_user_1 离职").phone is None
    assert route("@_user_1 重置 12345").phone == "12345"      # typo reaches validation
