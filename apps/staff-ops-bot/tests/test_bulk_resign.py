"""批量离职: internal temp workers of one organisation whose name starts with a prefix."""
import json
from types import SimpleNamespace as NS

import httpx

from app.bot import StaffOpsBot
from app.config import Config, FeatureCfg
from app.core.audit import Audit
from app.core.dms import DmsClient, StaticTokenProvider
from app.core.outcome import CONFIRM, DONE, DRY, ESCALATE, INVALID, NOTFOUND, Ctx
from app.features.bulk_resign import BulkResignService
from app.router import BULK_RESIGN, route
from tests.helpers import FakeLark

CTX = Ctx("ou_1", "oc_1", "om_1")
ORG = "EWR Sorting Management"
GROUPS = [{"groupId": 51, "groupName": "DFW01", "type": 3}]                    # as in the live DMS: it is NOT an organisation, it is a department
DEPTS = [{"deptId": 77, "deptName": ORG, "children": []}, {"deptId": 78, "deptName": "DFW Sorting Management", "children": []}]
# id, real name, status, mold, departments (the list's deptNames)
PEOPLE = [("E1", "EWR Alice", "0", "1", [ORG]), ("E2", "EWR Bob", "0", "1", [ORG]),
          ("E3", "ewr carol", "0", "1", [ORG]),                                  # case does not matter
          ("E4", "John EWR", "0", "1", [ORG]),                                   # does not START with it
          ("E5", "EWR Dave", "1", "1", [ORG]),                                   # already 离职
          ("E6", "EWR Erin", "0", "1", [ORG, "DFW Sorting Management"]),         # also in another department
          ("E7", "EWR Frank", "0", "0", [ORG])]                                  # 正式员工, not a temp worker


class FakeDms:
    def __init__(self, fail_for=()):
        self.status = {p[0]: p[2] for p in PEOPLE}
        self.writes, self.fail_for, self.list_calls = [], set(fail_for), []

    def handler(self, req: httpx.Request):
        path, ok = req.url.path, (lambda d: httpx.Response(200, json={"code": 200, "data": d}))  # noqa: E731
        body = json.loads(req.content) if req.content else {}
        if path.endswith("/getActiveAuthGroupDropBox"):
            return ok(GROUPS)
        if path.endswith("/treeListV2"):
            return ok(DEPTS)
        if path.endswith("/internalStaffUserPage/desensitize"):
            self.list_calls.append(body)
            assert body["deptId"] == 77 and body["groupId"] == ""                     # filtered by the department, not by an organisation
            recs = [{"userIdStr": i, "userId": n, "userNo": f"90{n}", "userName": "E***", "groupNames": "EWR01", "deptNames": ",".join(d),
                     "status": self.status[i], "userMold": m} for n, (i, _name, _s, m, d) in enumerate(PEOPLE, 1) if m == body["userMold"] and ORG in d]
            return ok({"records": recs, "total": len(recs), "size": 50, "current": 1, "pages": 1})
        if path.endswith("/getUserDetail"):
            n, (i, name, _s, m, d) = next((n, p) for n, p in enumerate(PEOPLE, 1) if p[0] == body["userIdStr"])
            return ok({"userId": n, "userNo": f"90{n}", "userName": name, "status": self.status[i], "userMold": m, "phoneNumber": "7725550001",
                       "baseUserGroupsInfoVOS": [], "depts": [77]})
        if path.endswith("/internalStaffUserUpdate"):
            uid = body["userId"]
            i = PEOPLE[uid - 1][0]
            if i in self.fail_for:
                return httpx.Response(200, json={"code": 500, "msg": "boom", "data": None})
            self.writes.append(body)
            self.status[i] = body["status"]
            return ok(True)
        return httpx.Response(404)

    def client(self):
        return DmsClient("https://x/prod-api", "tag", StaticTokenProvider("t"), transport=httpx.MockTransport(self.handler))


def svc(tmp_path, fake, dry=False):
    return BulkResignService(fake.client(), Audit(str(tmp_path / "a.db")), dry)


def test_router_reads_the_three_filters():
    for t in ("批量离职 类型=临时工 组织=EWR Sorting Management 姓名开头=EWR", "批量离职 临时工 所属组织为EWR Sorting Management，姓名开头为EWR",
              "批量设为离职 内部临时员工 组织:EWR Sorting Management 姓名以EWR开头"):
        r = route("@_user_1 " + t)
        assert r.feature == BULK_RESIGN and r.site == "EWR Sorting Management" and r.rest == "EWR" and r.words == ("临时工",), t
    assert route("@_user_1 批量离职 正式员工 组织=A 姓名开头=EWR").words == ("正式员工",)
    assert route("@_user_1 批量离职 组织=EWR Sorting Management 姓名开头=EWR").words == ()          # no type written: refused later
    assert route("@_user_1 离职 7725550001").feature == "status"


def test_prepare_applies_exactly_the_three_filters_and_writes_nothing(tmp_path):
    fake = FakeDms()
    out, plan = svc(tmp_path, fake).prepare("ewr sorting management", "EWR", CTX, kind="临时工")
    assert out.kind == CONFIRM and [w.name for w in plan.people] == ["EWR Alice", "EWR Bob", "ewr carol"]      # not John EWR, Dave (left), Frank (正式)
    assert len(plan.others) == 1 and "EWR Erin" in plan.others[0] and fake.writes == []                       # Erin is also in DFW01: listed, never touched


def test_prepare_refusals(tmp_path):
    s = svc(tmp_path, FakeDms())
    P = lambda g, p, kind="临时工": s.prepare(g, p, CTX, kind=kind)                        # noqa: E731
    assert P("", "EWR")[0].kind == INVALID and P("EWR Sorting Management", "")[0].kind == INVALID
    out, _ = P("EWR Sorting Management", "EWR", kind="")
    assert out.kind == INVALID and "没有写员工类型" in out.text                               # the type is one of the three filters: it must be written
    assert P("EWR Sorting Management", "E")[0].kind == INVALID                              # a one-letter prefix is far too wide
    out, _ = P("No Such Org", "EWR")
    assert out.kind == NOTFOUND and "找不到所属组织或部门" in out.text
    out, _ = P("EWR Sorting Management", "ZZZ")
    assert out.kind == NOTFOUND and "没有符合条件" in out.text and "所属部门" in out.text


def test_execute_sets_each_person_to_left_verifies_and_audits_before_and_after(tmp_path):
    import sqlite3
    fake = FakeDms()
    s = svc(tmp_path, fake)
    out = s.execute(77, "EWR", 3, False, CTX, scope="dept")
    assert out.kind == DONE and "已设为离职 3 人" in out.text
    assert sorted(w["userName"] for w in fake.writes) == ["EWR Alice", "EWR Bob", "ewr carol"] and all(w["status"] == "1" and w["userType"] == "00" for w in fake.writes)
    assert fake.status["E4"] == "0" and fake.status["E6"] == "0" and fake.status["E7"] == "0"             # nobody else moved
    ev = [r[0] for r in sqlite3.connect(tmp_path / "a.db").execute("select event from audit order by rowid")]
    assert ev.count("attempt") == 3 and ev.count("ok") == 3


def test_execute_refuses_when_the_list_changed_dry_run_and_repeated_failures(tmp_path):
    fake = FakeDms()
    assert svc(tmp_path, fake).execute(77, "EWR", 2, False, CTX, scope="dept").kind == INVALID and fake.writes == []     # the card said 2, it is 3 now
    assert svc(tmp_path, fake).execute(77, "EWR", 3, True, CTX, scope="dept").kind == DRY and fake.writes == []
    bad = FakeDms(fail_for=["E1", "E2", "E3"])
    out = svc(tmp_path, bad).execute(77, "EWR", 3, False, CTX, scope="dept")
    assert out.kind == ESCALATE and "连续 3 人失败" in out.text and bad.writes == []


def _bot(tmp_path, fake, allowed=("ou_1",)):
    cfg = Config(status=FeatureCfg(True, False, ["oc_1"], []), bot_allowed_open_ids=list(allowed), reset_it_open_ids=["ou_1"])
    lark = FakeLark()
    return StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "b.db")), lark), lark


def _click(value, who="ou_1", chat="oc_1", card="cardB"):
    return NS(event=NS(action=NS(value=value, form_value=None), operator=NS(open_id=who),
                       context=NS(open_chat_id=chat, open_message_id=card)))


def test_bot_flow_card_click_once_and_access(tmp_path):
    import time
    fake = FakeDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 批量离职 类型=临时工 组织=EWR Sorting Management 姓名开头=EWR")
    end = time.time() + 5
    while not lark.sent and time.time() < end:
        time.sleep(0.02)
    (_t, card), = lark.sent
    text = str(card)
    assert "将把 3 人设为【离职】" in text and "EWR Alice" in text and "John EWR" not in text and fake.writes == []
    value = card["elements"][1]["actions"][0]["value"]
    assert value["act"] == "bulk_resign" and value["n"] == 3 and value["kind"] == "临时工" and "临时工" in text
    assert b.on_card(_click(value, who="ou_evil")).toast.content.startswith("只有发起人")
    assert "处理中" in b.on_card(_click(value)).toast.content
    b._pool.shutdown(wait=True)
    assert len(fake.writes) == 3
    assert "已处理过" in b.on_card(_click(value)).toast.content and len(fake.writes) == 3


def test_bot_only_the_it_group_or_owner_may_start_it(tmp_path):
    fake = FakeDms()
    b, lark = _bot(tmp_path, fake, allowed=["ou_1", "ou_2"])
    b._handle(Ctx("ou_2", "oc_1", "om_2"), "@_user_1 批量离职 类型=临时工 组织=EWR Sorting Management 姓名开头=EWR")      # in the bot list, not IT / owner
    import time
    time.sleep(0.3)
    assert lark.sent == [] and fake.writes == []


def test_the_type_filter_is_real_regular_employees_are_selected_only_when_asked_for(tmp_path):
    fake = FakeDms()
    s = svc(tmp_path, fake)
    out, plan = s.prepare("EWR Sorting Management", "EWR", CTX, kind="正式员工")
    assert out.kind == CONFIRM and [w.name for w in plan.people] == ["EWR Frank"] and plan.kind == "正式员工"      # only when asked for
    out = s.execute(77, "EWR", 3, False, CTX, kind="临时工", scope="dept")
    assert out.kind == DONE and fake.status["E7"] == "0"                                    # the 正式员工 E7 was never touched


def test_one_resign_form_serves_a_single_person_and_a_batch(tmp_path):
    from app.router import MENU_FORMS, MENU_ITEMS
    assert "bulk_resign" not in MENU_ITEMS and "bulk_resign" not in MENU_FORMS                 # no separate button any more
    title, fields, tpl = MENU_FORMS["status"]
    assert [f[0] for f in fields] == ["op", "phone"]                                             # ONE input box (+ the action drop-down)
    fake = FakeDms()
    b, lark = _bot(tmp_path, fake, allowed=["ou_1", "ou_2"])
    seen = []
    b._pool.submit = lambda fn, ctx, text: seen.append(text)
    b._handle(CTX, "@_user_1 菜单")
    labels = [e["actions"][0]["text"]["content"] for e in lark.sent[-1][1]["elements"] if e["tag"] == "action"]
    assert any("离职" in x for x in labels) and not any("批量离职" in x for x in labels)
    b._send_form("oc_1", "om_f", "ou_1", "status", True)
    submit = lark.sent[-1][1]["elements"][0]["elements"][-1]["value"]

    def go(form, who="ou_1"):
        ev = _click(submit, who=who)
        ev.event.action.form_value = form
        return b.on_card(ev).toast.content
    assert "已提交" in go({"op": "离职", "phone": "7725550001"}) and seen[-1] == "离职 7725550001"                      # one number: one person
    assert "已提交" in go({"op": "离职", "phone": "７７２５５５０００１，7725550002、GL700509\n501059；772 555 0003"})
    assert seen[-1] == "离职 7725550001 7725550002 GL700509 501059 7725550003"                              # several, any separator, full-width too
    from app.router import route
    assert [t for _k, t in route("@_user_1 " + seen[-1]).targets] == ["7725550001", "7725550002", "GL700509", "501059", "7725550003"]
    assert "已提交" in go({"op": "离职", "phone": "类型=临时工 组织=EWR Sorting Management 姓名开头=EWR"})
    assert seen[-1] == "批量离职 类型=临时工 组织=EWR Sorting Management 姓名开头=EWR"                       # no number at all: the filters
    assert "请填写" in go({"op": "离职", "phone": ""})                                                      # nothing: asked for
    assert "复职请填" in go({"op": "复职", "phone": "类型=临时工 组织=A 姓名开头=EWR"})
    b._send_form("oc_1", "om_g", "ou_2", "status", True)                                                  # a person who is in the bot list but not an admin
    ev = _click(lark.sent[-1][1]["elements"][0]["elements"][-1]["value"], who="ou_2")
    ev.event.action.form_value = {"op": "离职", "phone": "类型=临时工 组织=A 姓名开头=EWR"}
    assert "管理员" in b.on_card(ev).toast.content
    ev.event.action.form_value = {"op": "离职", "phone": "7725550001"}
    assert "已提交" in b.on_card(ev).toast.content and seen[-1] == "离职 7725550001"                       # ... but one person is fine


def test_bulk_resign_shows_a_progress_bar_that_ends_at_100_percent(tmp_path):
    import time
    fake = FakeDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 批量离职 类型=临时工 组织=EWR Sorting Management 姓名开头=EWR")
    end = time.time() + 5
    while not lark.sent and time.time() < end:
        time.sleep(0.02)
    value = lark.sent[-1][1]["elements"][1]["actions"][0]["value"]
    b.on_card(_click(value))
    b._pool.shutdown(wait=True)
    bars = [c for _t, c in lark.sent if "update_multi" in str(c.get("config"))]
    assert len(bars) == 1 and "0 / 3" in str(bars[0]) and "░░░░░░░░░░░░░░░░░░░░" in str(bars[0])        # sent once, at 0 %
    last = lark.updates[-1][1]
    assert "100%" in str(last) and "已处理 **3 / 3**" in str(last) and "已完成" in str(last["header"]) and len(fake.writes) == 3
