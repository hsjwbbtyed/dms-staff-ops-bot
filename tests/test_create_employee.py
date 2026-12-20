"""创建内部员工: a regular internal employee from an HR employee number (HAR 内部员工创建_log.har)."""
import json
import sqlite3
from types import SimpleNamespace as NS

import httpx

from app.bot import StaffOpsBot
from app.config import Config, FeatureCfg
from app.core.audit import Audit
from app.core.dms import DmsClient, StaticTokenProvider
from app.core.outcome import CONFIRM, DONE, DRY, ESCALATE, INVALID, NOTFOUND, Ctx
from app.features.create_employee import CreateEmployeeService
from app.features.create_staff import CreateService
from app.features.fleet_add import FleetService
from app.router import CREATE_EMP, route
from tests.helpers import FakeLark

CTX = Ctx("ou_1", "oc_1", "om_1")
GROUPS = [{"groupId": 2418, "groupName": "DFW01", "type": 3}]
POSTS = {2418: [(259, "站点路区集包", "000308"), (98, "Dispatcher", "000100")]}
DEPTS = [{"deptId": 88, "deptName": "NE Team", "children": []}]
HR = {"GU700043": {"uid": "20001102", "job_number": "GU700043", "name": "TEST PERSON", "email": "tp@gofo.com", "freeze_lark": 0}}


class FakeDms:
    def __init__(self, existing_jobs=(), existing_phones=(), add_fails=None):
        self.existing_jobs, self.existing_phones, self.add_fails = set(existing_jobs), set(existing_phones), add_fails
        self.created = []

    def handler(self, req: httpx.Request):
        path, ok = req.url.path, (lambda d: httpx.Response(200, json={"code": 200, "data": d}))  # noqa: E731
        body = json.loads(req.content) if req.content else {}
        if path.endswith("/getActiveAuthGroupDropBox"):
            return ok(GROUPS)
        if path.endswith("/listGroupPostLessCurrWeight"):
            return ok([{"postId": p, "postName": n, "postCode": c} for p, n, c in POSTS[int(req.url.params["groupId"])]])
        if path.endswith("/getUserNo"):
            return ok("000004")
        if path.endswith("/treeListV2"):
            return ok(DEPTS)
        if path.endswith("/getUicInfoByJobNumList"):
            return ok(HR.get(req.url.params["jobNum"]))
        if path.endswith("/internalStaffUserPage/desensitize") or path.endswith("/externalStaffUserPage/desensitize"):
            hit = (body.get("jobNumber") in self.existing_jobs) or (body.get("phoneNumber") in self.existing_phones)
            return ok({"records": [{"userIdStr": "X", "userNo": "000001", "userName": "x", "jobNumber": body.get("jobNumber", ""),
                                    "status": "0"}] if hit else []})
        if path.endswith("/internalStaffUserAdd"):
            if self.add_fails:
                return httpx.Response(200, json={"code": 500, "msg": self.add_fails, "data": None})
            self.created.append(body)
            return ok({"userId": "UID1", "type": "1"})
        return httpx.Response(404)

    def client(self):
        return DmsClient("https://x/prod-api", "tag", StaticTokenProvider("t"), transport=httpx.MockTransport(self.handler))


def svc(tmp_path, fake, dry=False):
    dms, audit = fake.client(), Audit(str(tmp_path / "a.db"))
    fleet = FleetService(dms, audit, False)
    staff = CreateService(dms, audit, fleet, dry_run=dry, email_domains=["gofo.com"], target_email_domains=[])
    return CreateEmployeeService(dms, audit, fleet, staff, dry_run=dry), tmp_path / "a.db"


def test_router_wording_and_what_it_does_not_take():
    for t in ("创建内部员工 GU700043 7725550001 DFW01 站点路区集包 NE Team", "新建正式员工 GU700043 DFW01 7725550001 NE Team 站点路区集包",
              "create employee GU700043 7725550001 DFW01 Dispatcher NE Team"):
        r = route("@_user_1 " + t)
        assert r.feature == CREATE_EMP and r.job == "GU700043" and r.phones == ("7725550001",), t
        assert "DFW01" in r.words and "GU700043" not in r.words
    assert route("@_user_1 创建内部员工").feature == CREATE_EMP and not route("@_user_1 创建内部员工").job
    assert route("@_user_1 创建 TAL-AMG DSP Sorter NE Team 7725550001 a@gmail.com").feature == "create_staff"
    assert route("@_user_1 添加 内部 GU700043 DFW01 Dispatcher").feature == "fleet_add"       # adding a post is not creating a person
    assert route("@_user_1 新增临时工").feature == "create_staff"


def test_prepare_takes_name_and_mailbox_from_hr_and_writes_nothing(tmp_path):
    fake = FakeDms()
    s, _ = svc(tmp_path, fake)
    out, plan = s.prepare("gu700043", ("7725550001",), ("DFW01", "站点路区集包", "NE", "Team"), CTX)
    assert out.kind == CONFIRM and plan.name == "TEST PERSON" and plan.email == "tp@gofo.com" and plan.job == "GU700043"
    assert (plan.group.group_id, plan.post_id, plan.dept_id) == (2418, 259, 88) and fake.created == []


def test_prepare_refusals(tmp_path):
    s, _ = svc(tmp_path, FakeDms(existing_phones=["7725550002"]))
    cases = [(("", ("7725550001",), ("DFW01", "Dispatcher", "NE", "Team")), INVALID, "工号"),
             (("GU700043", (), ("DFW01", "Dispatcher", "NE", "Team")), INVALID, "手机号"),
             (("GU700043", ("1234",), ("DFW01", "Dispatcher", "NE", "Team")), INVALID, "手机号"),
             (("GU700043", ("7725550001",), ()), INVALID, "缺少"),
             (("GU999999", ("7725550001",), ("DFW01", "Dispatcher", "NE", "Team")), NOTFOUND, "人事系统"),
             (("GU700043", ("7725550002",), ("DFW01", "Dispatcher", "NE", "Team")), INVALID, "已经有账号"),
             (("GU700043", ("7725550001",), ("NOPE", "Dispatcher", "NE", "Team")), NOTFOUND, "组织"),
             (("GU700043", ("7725550001",), ("DFW01", "Dispatcher", "Nowhere")), INVALID, "部门")]
    for args, kind, word in cases:
        out, plan = s.prepare(*args, CTX)
        assert out.kind == kind and plan is None and word in out.text, (args, out.text)
    s2, _ = svc(tmp_path, FakeDms(existing_jobs=["GU700043"]))
    out, _ = s2.prepare("GU700043", ("7725550001",), ("DFW01", "Dispatcher", "NE", "Team"), CTX)
    assert out.kind == INVALID and "工号 GU700043 已经有账号" in out.text


def test_execute_writes_the_har_body_and_audits_before_and_after(tmp_path):
    fake = FakeDms()
    s, db = svc(tmp_path, fake)
    out = s.execute("GU700043", "7725550001", 2418, 98, 88, False, CTX)
    assert out.kind == DONE and "TEST PERSON" in out.text and "000004" in out.text
    assert fake.created == [{"userNo": "000004", "jobNumber": "GU700043", "userName": "TEST PERSON", "status": "0", "email": "tp@gofo.com",
                             "userMold": "0", "openLogin": 0, "userType": "00", "country": "US", "depts": [88], "phoneNumber": "7725550001",
                             "baseUserGroupsDTOList": [{"groupId": 2418, "postList": [98]}]}]
    ev = [r[0] for r in sqlite3.connect(db).execute("select event from audit order by rowid")]
    assert ev[-2:] == ["attempt", "ok"]


def test_execute_dry_run_taken_and_dms_refusal(tmp_path):
    fake = FakeDms()
    s, _ = svc(tmp_path, fake)
    out = s.execute("GU700043", "7725550001", 2418, 98, 88, True, CTX)
    assert out.kind == DRY and fake.created == []
    out = svc(tmp_path, FakeDms(existing_jobs=["GU700043"]))[0].execute("GU700043", "7725550001", 2418, 98, 88, False, CTX)
    assert out.kind == INVALID
    f2 = FakeDms(add_fails="所属组织已禁用")
    out = svc(tmp_path, f2)[0].execute("GU700043", "7725550001", 2418, 98, 88, False, CTX)
    assert out.kind == ESCALATE and "所属组织已禁用" in out.text and f2.created == []
    assert svc(tmp_path, FakeDms())[0].execute("GU700043", "7725550001", 9999, 98, 88, False, CTX).kind == NOTFOUND      # org gone since the card


def _bot(tmp_path, fake, allowed=("ou_1",)):
    cfg = Config(create=FeatureCfg(True, False, ["oc_1"], []), bot_allowed_open_ids=list(allowed), reset_it_open_ids=["ou_1"],
                 reset_email_domains=["gofo.com"])
    lark = FakeLark()
    return StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "b.db")), lark), lark


def _click(value, who="ou_1", chat="oc_1", card="cardE"):
    return NS(event=NS(action=NS(value=value, form_value=None), operator=NS(open_id=who),
                       context=NS(open_chat_id=chat, open_message_id=card)))


def test_bot_flow_card_click_and_access(tmp_path):
    fake = FakeDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 创建内部员工 GU700043 7725550001 DFW01 Dispatcher NE Team")
    (_t, card), = lark.sent
    assert "TEST PERSON" in str(card) and "tp@gofo.com" in str(card) and fake.created == []
    value = card["elements"][1]["actions"][0]["value"]
    assert value["act"] == "create_emp"
    assert b.on_card(_click(value, who="ou_evil")).toast.content.startswith("只有发起人")
    assert "处理中" in b.on_card(_click(value)).toast.content
    b._pool.shutdown(wait=True)
    assert len(fake.created) == 1 and fake.created[0]["jobNumber"] == "GU700043"
    assert "已处理过" in b.on_card(_click(value)).toast.content                   # a second click writes nothing
    assert len(fake.created) == 1


def test_bot_only_admins_and_the_bare_command_opens_the_form(tmp_path):
    fake = FakeDms()
    b, lark = _bot(tmp_path, fake, allowed=["ou_1", "ou_2"])
    b._handle(Ctx("ou_2", "oc_1", "om_2"), "@_user_1 创建内部员工 GU700043 7725550001 DFW01 Dispatcher NE Team")    # in the bot list, not an admin
    assert lark.sent == [] and fake.created == []
    b._handle(Ctx("ou_1", "oc_1", "om_3"), "@_user_1 创建内部员工")
    assert len(lark.sent) == 1 and "创建内部员工" in str(lark.sent[0][1])        # the form card


def test_create_hub_dropdown_opens_the_employee_and_temp_forms_and_bare_words_open_the_hub(tmp_path):
    import time
    b, lark = _bot(tmp_path, FakeDms())

    def wait(n):
        end = time.time() + 3
        while len(lark.sent) < n and time.time() < end:
            time.sleep(0.02)
    b._handle(CTX, "@_user_1 创建账号")                                      # which kind? the hub, not a temp-worker form
    assert "创建账号 · Create account" in str(lark.sent[-1][1]) and lark.sent[-1][1]["header"]["title"]["content"].startswith("创建账号")
    pick = next(e["actions"][0] for e in lark.sent[-1][1]["elements"] if e["tag"] == "action")
    for opt, marker in (("emp", "create_emp"), ("temp", "create_form")):
        n = len(lark.sent)
        ev = _click(pick["value"])
        ev.event.action.option = opt
        assert "卡片里填写" in b.on_card(ev).toast.content
        wait(n + 1)
        assert marker in str(lark.sent[n][1]) and "qid" in str(lark.sent[n][1])
    b._handle(Ctx("ou_1", "oc_1", "om_9"), "@_user_1 新增临时工")            # clearly a temp worker: straight to that form
    wait(len(lark.sent) + 1)
    assert "create_form" in str(lark.sent[-1][1])


def test_the_employee_form_has_the_department_dropdown_and_a_typed_override(tmp_path):
    import time
    b, lark = _bot(tmp_path, FakeDms())
    b._send_form("oc_1", "om_1", "ou_1", "create_emp", True)
    els = lark.sent[-1][1]["elements"][0]["elements"]
    names = [e.get("name") for e in els]
    assert names == ["job", "phone", "org", "post", "dept", "dept_text", "submit"]
    pick = next(e for e in els if e.get("name") == "dept")
    assert pick["tag"] == "select_static" and pick["required"] is False and [o["text"]["content"] for o in pick["options"]] == ["NE Team", "FL Team", "GL Team", "WE Team", "MS Team", "TX Team"]
    assert next(e for e in els if e.get("name") == "dept_text")["required"] is False
    submit = els[-1]["value"]
    seen = []
    b._pool.submit = lambda fn, ctx, text: seen.append(text)
    base = {"job": "GU700043", "phone": "7725550001", "org": "DFW01", "post": "Dispatcher"}

    def go(form):
        ev = _click(submit)
        ev.event.action.form_value = form
        return b.on_card(ev).toast.content
    assert "部门" in go({**base, "dept": "", "dept_text": ""})                               # neither: asked for
    assert "已提交" in go({**base, "dept": "88", "dept_text": ""}) and seen[-1].endswith("Dispatcher NE Team")
    assert "已提交" in go({**base, "dept": "88", "dept_text": "JFK"}) and seen[-1].endswith("Dispatcher JFK")      # typed wins
