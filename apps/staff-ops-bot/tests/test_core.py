import sqlite3

from app.core.audit import Audit
from app.core.dms import build_update_payload
from app.core.security import RateLimiter, check_access, email_allowed, validate_phone
from app.config import FeatureCfg
from tests.helpers import DETAIL


def test_validate_phone():
    # no length rule: the number is whatever digits were typed, kept exactly as written
    assert validate_phone("7725550001") == ("7725550001", "")
    assert validate_phone("17725550001") == ("17725550001", "")          # not rewritten (a hand-typed account may start with 1)
    assert validate_phone("772555001") == ("772555001", "")              # 9 digits
    assert validate_phone("77255500011") == ("77255500011", "")          # 11 digits
    assert validate_phone("20250000001") == ("20250000001", "")          # a labour worker's hand-typed account
    assert validate_phone("123456789012345678") == ("123456789012345678", "")
    assert validate_phone("0725550001") == ("0725550001", "")
    assert validate_phone("(772) 555-0001") == ("7725550001", "")        # formatting is stripped, digits are not touched
    assert validate_phone("") [0] is None and validate_phone("abc")[0] is None and "手机号" in validate_phone("abc")[1]


def test_update_payload_matches_frontend_shape():
    p = build_update_payload(DETAIL, "1")
    assert p["status"] == "1" and p["userType"] == "01" and p["openLogin"] == 0
    assert p["baseUserGroupsDTOList"] == [{"groupId": 83, "postList": [115]}, {"groupId": 1420, "postList": [115]}]
    assert "baseUserGroupsInfoVOS" not in p and len(p) == 21


def test_access_is_per_feature():
    assert "chat_id" in check_access(FeatureCfg(), "oc_1", "ou_1")
    f = FeatureCfg(allowed_chat_ids=["oc_1"], allowed_open_ids=["ou_1"])
    assert check_access(f, "oc_1", "ou_1") is None
    assert check_access(f, "oc_2", "ou_1") and check_access(f, "oc_1", "ou_2")


def test_rate_limiter_and_email_domain():
    rl = RateLimiter(2, 60)
    assert rl.allow("u", 0) and rl.allow("u", 1) and not rl.allow("u", 2) and rl.allow("u", 62)
    assert email_allowed(["gofo.com"], "a@GOFO.com") and not email_allowed(["gofo.com"], "a@x.com")
    assert email_allowed([], "a@x.com")


def test_audit_upgrades_old_db(tmp_path):
    path = str(tmp_path / "old.db")
    c = sqlite3.connect(path)       # schema of the old reset-only bot
    c.execute("CREATE TABLE audit (ts TEXT, requester_open_id TEXT, chat_id TEXT, email_masked TEXT, "
              "phone_masked TEXT, target_user_no TEXT, event TEXT, detail TEXT)")
    c.execute("INSERT INTO audit VALUES ('t','ou','oc','','','1','reset_ok','')")
    c.commit(); c.close()
    a = Audit(path)
    a.log(feature="status", event="ok", requester="ou", chat_id="oc", phone="7725550001")
    rows = sqlite3.connect(path).execute("select event, feature from audit order by rowid").fetchall()
    assert rows == [("reset_ok", None), ("ok", "status")]


def _limited_client(limited_times):
    import httpx
    from app.core.dms import DmsClient, StaticTokenProvider
    state = {"n": 0, "paths": []}
    slept = []

    def handler(req):
        state["paths"].append(req.url.path)
        state["n"] += 1
        if state["n"] <= limited_times:
            return httpx.Response(200, json={"code": 1100020, "msg": "请求频繁", "data": None})
        return httpx.Response(200, json={"code": 200, "data": {"userId": "I1", "type": "1"}})

    c = DmsClient("https://x/prod-api", "t", StaticTokenProvider("t"),
                  transport=httpx.MockTransport(handler), rate_limit_wait_s=25, sleep=slept.append)
    return c, state, slept


def test_reset_retries_once_after_rate_limit():
    c, state, slept = _limited_client(1)
    c.reset_internal("I1")
    assert slept == [25] and state["n"] == 2


def test_reset_gives_up_after_second_rate_limit():
    import pytest
    from app.core.dms import DmsRateLimited
    c, state, slept = _limited_client(2)
    with pytest.raises(DmsRateLimited):
        c.reset_internal("I1")
    assert slept == [25] and state["n"] == 2


def test_search_is_not_retried():
    import pytest
    from app.core.dms import DmsRateLimited
    c, state, slept = _limited_client(1)
    with pytest.raises(DmsRateLimited):
        c.search_external_by_phone("7725550001")
    assert slept == [] and state["n"] == 1


def test_login_provider_caches_and_refreshes():
    from app.core.dms import DmsAuthError, LoginTokenProvider, StaticTokenProvider
    calls = []
    lp = LoginTokenProvider("u", "p", login=lambda u, p, url, t: calls.append(1) or f"tok{len(calls)}")
    assert lp.get() == "tok1" and lp.get() == "tok1" and len(calls) == 1
    assert lp.refresh() == "tok2" and lp.get() == "tok2"
    sp = StaticTokenProvider("old", fallback=lp)
    assert sp.get() == "old" and sp.refresh() == "tok3" and sp.get() == "tok3"
    try:
        StaticTokenProvider("old").refresh()
        raise AssertionError("expected DmsAuthError")
    except DmsAuthError:
        pass


def test_login_provider_without_credentials_needs_human():
    import pytest
    from app.core.dms import LoginNeedsHuman, LoginTokenProvider
    with pytest.raises(LoginNeedsHuman):
        LoginTokenProvider("", "").get()


def test_bot_wide_allowlist_is_fail_closed_and_case_insensitive():
    from app.config import FeatureCfg
    from app.core.security import check_access
    f = FeatureCfg(True, True, ["oc_1"], [])                      # feature itself allows anyone in oc_1
    assert check_access(f, "oc_1", "ou_x") is None                # no bot-wide list -> unchanged
    assert check_access(f, "oc_1", "ou_x", ["ou_it"]) == "你没有使用该机器人的权限。"
    assert check_access(f, "oc_1", "OU_IT", ["ou_it"]) is None
    assert "尚未配置允许的群" in check_access(FeatureCfg(True, True, [], []), "oc_1", "ou_it", ["ou_it"])
    f2 = FeatureCfg(True, True, ["oc_1"], ["ou_other"])           # feature list still applies on top
    assert check_access(f2, "oc_1", "ou_it", ["ou_it"]) == "你没有使用该功能的权限。"


def test_bot_allowed_open_ids_parsing(monkeypatch):
    from app.config import Config
    monkeypatch.setenv("BOT_ALLOWED_OPEN_IDS", " OU_A , ou_b ,,")
    assert Config.from_env().bot_allowed_open_ids == ["ou_a", "ou_b"]
