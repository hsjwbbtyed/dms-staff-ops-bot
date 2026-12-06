import pytest

from app.router import QUERY_ORG, route


@pytest.mark.parametrize("text", ["查车队 TPA-TGD", "车队 TPA-TGD 存在吗", "TPA-TGD 是否存在", "check fleet TPA-TGD exists",
                                  "查 TPA-TGD 组织", "fleet TPA-TGD exist?", "有没有 TPA-TGD 这个车队", "check fleet TPA-TGD"])
def test_fleet_exists_phrasings(text):
    r = route("@_user_1 " + text)
    assert r and r.feature == QUERY_ORG and r.words == ("TPA-TGD",), (text, r)


def test_phone_commands_are_untouched():
    assert route("查 7725550001").feature == "query"
    assert route("添加 7725550001 LDJ-M88 Driver").feature == "fleet_add"


def test_login_failures_are_friendly_not_unhandled(tmp_path):
    """A missing/crashing headless browser at login used to surface as an unhandled error in the handler."""
    from app.core.dms import DmsAuthError, LoginTokenProvider

    def boom(*a, **k):
        raise RuntimeError("BrowserType.launch: Executable doesn't exist at /x. Looks like Playwright was just installed")
    prov = LoginTokenProvider("user", "pw", login=boom)
    try:
        prov.get()
        raise AssertionError("must raise")
    except DmsAuthError as e:                                  # every feature already turns this into a friendly reply
        assert "playwright install chromium" in str(e)


def test_query_accepts_any_number_length_and_searches_the_number_as_written(tmp_path):
    """Made-up test numbers (11+ digits, internal staff) must be looked up as typed, not cut to 10 digits."""
    from app.core.audit import Audit
    from app.core.dms import Staff
    from app.core.outcome import DONE, INVALID, NOTFOUND, Ctx
    from app.features.query import QueryService

    asked = []

    class D:
        def search_external_by_phone(self, p): return []
        def search_internal_by_phone(self, p):
            asked.append(p)
            return [Staff("internal", "U1", "512001", "N", "", "", "", "0")] if p == "15550100001" else []
        def get_detail(self, uid): return {"phoneNumber": "15550100001", "userName": "Test", "status": "0", "baseUserGroupsInfoVOS": []}
        def user_bind_menus(self, uid): return []
        def list_groups(self): return []
    svc = QueryService(D(), Audit(str(tmp_path / "q.db")))
    out, card = svc.run("15550100001", Ctx("ou_1", "oc_1", "om_1"))
    assert out.kind == DONE and card and asked[0] == "15550100001"        # as written, 11 digits starting with 1
    assert svc.run("99999999999999", Ctx("ou_1", "oc_1", "om_1"))[0].kind == NOTFOUND       # 14 digits is fine, just not found
    assert svc.run("12345", Ctx("ou_1", "oc_1", "om_1"))[0].kind == INVALID                  # too short is still a typo


def test_query_by_employee_number_six_digits_without_gl(tmp_path):
    from app.core.audit import Audit
    from app.core.dms import Staff
    from app.core.outcome import DONE, NOTFOUND, Ctx
    from app.features.query import QueryService
    from app.router import QUERY, route

    for text, job, phone in (("@_user_1 查 700001", "700001", "700001"), ("@_user_1 查 GL700001", "GL700001", "700001"),
                             ("@_user_1 查 5550100002", "", "5550100002"), ("@_user_1 查 15550100001", "", "15550100001")):
        r = route(text)
        assert (r.feature, r.job, r.phone) == (QUERY, job, phone), text

    calls = []

    class D:
        def search_internal_by_job_number(self, j):
            calls.append(("job", j))
            return [Staff("internal", "U7", "454000", "N", "", "", "", "0", job_number="GL700001")] if j == "GL700001" else []
        def search_internal_by_user_no(self, n): calls.append(("uno", n)); return []
        def search_external_by_user_no(self, n): calls.append(("ext", n)); return []
        def search_external_by_phone(self, p): return []
        def search_internal_by_phone(self, p): return []
        def get_detail(self, uid): return {"phoneNumber": "9998887777", "userName": "Test", "status": "0", "baseUserGroupsInfoVOS": []}
        def user_bind_menus(self, uid): return []
        def list_groups(self): return []
    svc = QueryService(D(), Audit(str(tmp_path / "q.db")))
    out, card = svc.run("700001", Ctx("ou_1", "oc_1", "om_1"), "700001")
    assert out.kind == DONE and card                                       # found through GL + the bare number
    assert ("job", "GL700001") in calls and ("job", "700001") in calls and ("ext", "700001") in calls
    out, card = svc.run(None, Ctx("ou_1", "oc_1", "om_1"), "123456")
    assert out.kind == NOTFOUND and "工号 123456 没查到" in out.text and "核对手机号" not in out.text and card is None


def test_query_several_numbers_one_per_line(tmp_path):
    from app.core.outcome import DONE, NOTFOUND, Outcome
    from app.router import QUERY, route
    from tests.test_bot import bot
    from tests.helpers import FakeDms

    for text in ("@_user_1 查\n7725550001\n7725550002", "@_user_1 查 7725550001\n(772) 555-0002\n", "@_user_1 7725550001\n7725550002",
                 "@_user_1 查询\r\n7725550001\r\n7725550002\r\n7725550001"):
        r = route(text)
        assert r and r.feature == QUERY and r.targets == (("7725550001", ""), ("7725550002", "")), text
    r = route("@_user_1 查\n700001\n7725550002")                                  # an employee number and a phone
    assert r.targets == (("700001", "700001"), ("7725550002", ""))
    assert route("@_user_1 查 7725550001").targets == ()                           # one line is the old single lookup
    assert route("@_user_1 离职\n7725550001\n7725550002") is None or route("@_user_1 离职\n7725550001\n7725550002").feature != QUERY

    b, lark = bot(tmp_path, FakeDms())
    seen = []

    def fake_run(phone, ctx, job="", full=True):
        seen.append((phone, job))
        return (Outcome(DONE, "ok"), {"elements": [{"text": {"content": phone}}]}) if phone != "7725550002" \
            else (Outcome(NOTFOUND, "查不到"), None)
    b.query.run = fake_run
    b._query_many(route("@_user_1 查\n7725550001\n7725550002\n7725550003"), type("C", (), {"chat_id": "oc_1", "message_id": "om_1", "requester": "ou_1"})())
    assert seen == [("7725550001", ""), ("7725550002", ""), ("7725550003", "")]
    assert len([m for m in lark.sent if m[0] == "interactive"]) == 2                 # a card per person found
    assert "查到 2 个" in lark.replies[-1] and "7725550002" in lark.replies[-1] and lark.reactions == ["om_1"]

    many = route("@_user_1 查\n" + "\n".join(f"77255500{i:02d}" for i in range(11)))
    lark.replies.clear()
    b._query_many(many, type("C", (), {"chat_id": "oc_1", "message_id": "om_2", "requester": "ou_1"})())
    assert "最多查 10" in lark.replies[-1] and len(seen) == 3                        # nothing looked up when over the cap


def test_bot_answers_fleet_existence_questions_instead_of_asking_for_a_phone_number(tmp_path):
    from app.bot import StaffOpsBot
    from app.config import Config, FeatureCfg
    from app.core.audit import Audit
    from app.core.outcome import Ctx
    from tests.helpers import FakeLark
    from tests.test_fleet_add import FakeFleetDms
    cfg = Config(query=FeatureCfg(True, False, ["oc_1"], []), bot_allowed_open_ids=["ou_1"])
    lark = FakeLark()
    b = StaffOpsBot(cfg, FakeFleetDms().client(), Audit(str(tmp_path / "q.db")), lark)
    for text in ("@_user_1 查车队 TEST-DSP", "@_user_1 TEST-DSP 是否存在", "@_user_1 check fleet NOPE-XX"):
        b._handle(Ctx("ou_1", "oc_1", "om_1"), text)
    assert all("没有识别到手机号" not in r for r in lark.replies) and len(lark.replies) == 3
    assert "存在" in lark.replies[0] and "TEST-DSP" in lark.replies[1]


def test_unrecognised_query_lists_supported_formats(tmp_path):
    from app.bot import StaffOpsBot
    from app.config import Config, FeatureCfg
    from app.core.audit import Audit
    from app.core.outcome import Ctx
    from tests.helpers import FakeLark
    from tests.test_fleet_add import FakeFleetDms
    cfg = Config(query=FeatureCfg(True, False, ["oc_1"], []), bot_allowed_open_ids=["ou_1"])
    lark = FakeLark()
    b = StaffOpsBot(cfg, FakeFleetDms().client(), Audit(str(tmp_path / "q.db")), lark)
    b._handle(Ctx("ou_1", "oc_1", "om_1"), "@_user_1 查 哈哈12")
    r = lark.replies[-1]
    assert "没有识别到手机号" in r and "手机号" in r and "工号" in r and "查车队" in r
