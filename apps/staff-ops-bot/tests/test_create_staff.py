import json
import sqlite3
from types import SimpleNamespace as NS

import httpx

from app.bot import StaffOpsBot
from app.config import Config, FeatureCfg
from app.core.audit import Audit
from app.core.dms import DmsClient, StaticTokenProvider
from app.core.outcome import CONFIRM, DONE, DRY, ESCALATE, INVALID, Ctx
from app.features.create_staff import CreateService
from app.features.fleet_add import FleetService
from app.router import CREATE, route
from tests.helpers import FakeLark, sent_text

CTX = Ctx("ou_1", "oc_1", "om_1")
GROUPS = [{"groupId": 1390, "groupName": "TAL-AMG", "type": 2}, {"groupId": 2444, "groupName": "TAL-BPN", "type": 2}]
POSTS = {1390: [(168, "DSP Sorter", "000210"), (266, "Driver Sorter", "000315")], 2444: [(168, "DSP Sorter", "000210")]}
DEPTS = {"data": [{"deptId": 83, "deptName": "Ops", "children": [{"deptId": 86, "deptName": "NE Team", "children": []}]}]}
EMAIL = "someone@gmail.com"


class FakeCreateDms:
    def __init__(self, existing=(), fail_msg=None, fail_on=None, pwd_fails=False):
        self.existing, self.fail_msg, self.fail_on, self.pwd_fails = set(existing), fail_msg, fail_on, pwd_fails
        self.created, self.sent, self.n = [], [], 5

    def handler(self, req: httpx.Request):
        path, ok = req.url.path, (lambda d: httpx.Response(200, json={"code": 200, "data": d}))  # noqa: E731
        body = json.loads(req.content) if req.content else {}
        if path.endswith("/getActiveAuthGroupDropBox"):
            return ok(GROUPS)
        if path.endswith("/listGroupPostLessCurrWeight"):
            return ok([{"postId": p, "postName": n, "postCode": c} for p, n, c in POSTS[int(req.url.params["groupId"])]])
        if path.endswith("/treeListV2"):
            return httpx.Response(200, json={"code": 200, **DEPTS})
        if path.endswith("/getUserNo"):
            self.n += 1
            return ok(f"{self.n:06d}")
        if path.endswith("/internalStaffUserPage/desensitize") or path.endswith("/externalStaffUserPage/desensitize"):
            hit = body.get("phoneNumber") in self.existing
            return ok({"records": [{"userIdStr": "X", "userNo": "000001", "userName": "x", "status": "0"}] if hit else []})
        if path.endswith("/internalStaffInformalUserAdd"):
            if self.fail_msg and (self.fail_on is None or body["phoneNumber"] == self.fail_on):
                return httpx.Response(200, json={"code": 500, "msg": self.fail_msg, "data": None})
            self.created.append(body)
            return ok({"userId": f"UID{len(self.created)}", "type": "2"})
        if path.endswith("/sendUserPwd"):
            if self.pwd_fails:
                return httpx.Response(200, json={"code": 500, "msg": "mail down", "data": None})
            self.sent.append(body)
            return ok(None)
        return httpx.Response(404)

    def client(self):
        return DmsClient("https://x/prod-api", "tag", StaticTokenProvider("t"), transport=httpx.MockTransport(self.handler))


def svc(tmp_path, fake, dry=False):
    dms, audit = fake.client(), Audit(str(tmp_path / "a.db"))
    return CreateService(dms, audit, FleetService(dms, audit, False), dry_run=dry, email_domains=["gofo.com"],
                         target_email_domains=["gmail.com", "outlook.com"]), tmp_path / "a.db"


def run(s, text):
    r = route(text)
    assert r.feature == CREATE
    return s.prepare(r.phones, r.words, r.email, CTX, r.dry), r


def test_router_any_order_dept_with_space_and_glued_words():
    for t in (f"@_user_1 创建 TAL-AMG DSP Sorter NE Team 7725550001 7725550002 {EMAIL}",
              f"@_user_1 {EMAIL} 7725550001,7725550002 NE Team 创建 DSP Sorter TAL-AMG",
              f"@_user_1 create 账号 NE Team TAL-AMG DSP Sorter (772) 555-0001 772-555-0002 {EMAIL}"):
        r = route(t)
        assert r.feature == CREATE and r.phones == ("7725550001", "7725550002") and r.email == EMAIL
        assert sorted(r.words) == sorted(["TAL-AMG", "DSP", "Sorter", "NE", "Team"])


def test_prepare_finds_org_post_and_department_in_any_order(tmp_path):
    fake = FakeCreateDms()
    s, _ = svc(tmp_path, fake)
    (out, plan), _r = run(s, f"@_user_1 创建 NE Team DSP Sorter 7725550001 7725550002 TAL-AMG {EMAIL}")
    assert out.kind == CONFIRM and fake.created == []
    assert (plan.group.name, plan.post_id, plan.dept_id, plan.phones, plan.email) == (
        "TAL-AMG", 168, 86, ("7725550001", "7725550002"), EMAIL)


def test_missing_or_wrong_parts_are_refused_with_a_reason(tmp_path):
    s, _ = svc(tmp_path, FakeCreateDms())
    (out, plan), _ = run(s, f"@_user_1 创建 TAL-AMG DSP Sorter 7725550001 {EMAIL}")           # no department
    assert out.kind == INVALID and plan is None and "部门" in out.text and "NE Team" in out.text
    (out, _), _ = run(s, "@_user_1 创建 TAL-AMG DSP Sorter NE Team 7725550001")             # no mailbox
    assert out.kind == INVALID and "邮箱" in out.text
    (out, _), _ = run(s, f"@_user_1 创建 TAL-AMG DSP Sorter NE Team {EMAIL}")                # no phone
    assert out.kind == INVALID and "手机号" in out.text
    (out, _), _ = run(s, "@_user_1 创建 TAL-AMG DSP Sorter NE Team 7725550001 a@evil.com")
    assert out.kind == INVALID and "域名" in out.text
    (out, _), _ = run(s, f"@_user_1 创建 TAL-AMG Nonsense NE Team 7725550001 {EMAIL}")        # unknown post
    assert out.kind != CONFIRM and "DSP Sorter" in out.text
    nums = " ".join(f"77255500{i:02d}" for i in range(1, 7))
    (out, _), _ = run(s, f"@_user_1 创建 TAL-AMG DSP Sorter NE Team {nums} {EMAIL}")           # six accounts
    assert out.kind == INVALID and "最多" in out.text


def test_existing_phone_is_skipped_and_never_created_twice(tmp_path):
    fake = FakeCreateDms(existing={"7725550001"})
    s, _ = svc(tmp_path, fake)
    (out, plan), _ = run(s, f"@_user_1 创建 TAL-AMG DSP Sorter NE Team 7725550001 7725550002 {EMAIL}")
    assert plan.phones == ("7725550002",) and "7725550001" in plan.exists[0]
    res = s.execute(1390, 168, 86, ["7725550001", "7725550002"], EMAIL, False, CTX)           # state read again at execution
    assert res.kind == DONE and [b["phoneNumber"] for b in fake.created] == ["7725550002"] and "已跳过" in res.text
    (out, plan), _ = run(s, f"@_user_1 创建 TAL-AMG DSP Sorter NE Team 7725550001 {EMAIL}")
    assert out.kind == INVALID and plan is None


def test_execute_builds_the_har_body_and_mails_each_password(tmp_path):
    fake = FakeCreateDms()
    s, db = svc(tmp_path, fake)
    res = s.execute(1390, 168, 86, ["7725550001", "7725550002"], EMAIL, False, CTX)
    assert res.kind == DONE and "000006" in res.text and "000007" in res.text
    assert fake.created[0] == {"userNo": "000006", "userName": "7725550001", "status": "0", "userMold": "1", "openLogin": 0,
                               "userType": "00", "country": "US", "depts": [86], "phoneNumber": "7725550001",
                               "baseUserGroupsDTOList": [{"groupId": 1390, "postList": [168]}]}
    assert fake.sent == [{"email": EMAIL, "userId": "UID1"}, {"email": EMAIL, "userId": "UID2"}]
    assert [r[0] for r in sqlite3.connect(db).execute("select event from audit order by id")] == ["attempt", "ok", "attempt", "ok"]


def test_dry_run_writes_nothing(tmp_path):
    fake = FakeCreateDms()
    s, _ = svc(tmp_path, fake, dry=True)
    res = s.execute(1390, 168, 86, ["7725550001"], EMAIL, False, CTX)
    assert res.kind == DRY and fake.created == [] and fake.sent == []


def test_dms_refusal_stops_the_batch_and_reaches_the_owner(tmp_path):
    fake = FakeCreateDms(fail_msg="部门不能为空", fail_on="7725550002")
    s, _ = svc(tmp_path, fake)
    res = s.execute(1390, 168, 86, ["7725550001", "7725550002", "7725550003"], EMAIL, False, CTX)
    assert res.kind == ESCALATE and "部门不能为空" in res.text and "7725550001" in res.text and "7725550003" in res.text
    assert "部门不能为空" in res.owner_note and len(fake.created) == 1
    fake2 = FakeCreateDms(pwd_fails=True)
    res = svc(tmp_path, fake2)[0].execute(1390, 168, 86, ["7725550001"], EMAIL, False, CTX)
    assert res.kind == ESCALATE and "账号" in res.text and "密码" in res.text and len(fake2.created) == 1


def test_execute_refuses_unknown_or_tampered_values(tmp_path):
    fake = FakeCreateDms()
    s, _ = svc(tmp_path, fake)
    assert s.execute(1390, 999, 86, ["7725550001"], EMAIL, False, CTX).kind != DONE            # post not assignable
    assert s.execute(1390, 168, 7, ["7725550001"], EMAIL, False, CTX).kind != DONE             # department gone
    assert s.execute(1390, 168, 86, ["7725550001"], "a@evil.com", False, CTX).kind == INVALID
    assert fake.created == []


def _bot(tmp_path, fake, allowed=("ou_1",)):
    cfg = Config(create=FeatureCfg(True, False, ["oc_1"], []), bot_allowed_open_ids=list(allowed), reset_it_open_ids=list(allowed),
                 reset_email_domains=["gofo.com"])
    lark = FakeLark()
    return StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "b.db")), lark), lark


def _click(value, who="ou_1", chat="oc_1", card="cardC"):
    return NS(event=NS(action=NS(value=value), operator=NS(open_id=who),
                       context=NS(open_chat_id=chat, open_message_id=card)))


def test_bot_flow_card_confirm_cancel_and_access(tmp_path):
    fake = FakeCreateDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, f"@_user_1 创建 TAL-AMG DSP Sorter NE Team 7725550001 {EMAIL}")
    (msg_type, card), = lark.sent
    assert msg_type == "interactive" and fake.created == []
    value = card["elements"][1]["actions"][0]["value"]
    assert value["act"] == "create" and value["phones"] == ["7725550001"] and value["did"] == 86
    assert b.on_card(_click(value, who="ou_evil")).toast.content.startswith("只有发起人")
    assert "处理中" in b.on_card(_click(value)).toast.content
    b._pool.shutdown(wait=True)
    assert len(fake.created) == 1 and "已在 TAL-AMG" in sent_text(lark.sent[-1])
    assert "已处理过" in b.on_card(_click(value)).toast.content and len(fake.created) == 1


def test_bot_wide_allowlist_covers_create_message_and_card_click(tmp_path):
    fake = FakeCreateDms()
    b, lark = _bot(tmp_path, fake, allowed=["ou_it_member"])
    b._handle(CTX, f"@_user_1 创建 TAL-AMG DSP Sorter NE Team 7725550001 {EMAIL}")             # ou_1 is not on the list
    assert lark.replies == ["这个功能需要管理员权限。"] and not lark.sent and fake.created == []
    b._handle(Ctx("ou_it_member", "oc_1", "om_2"), f"@_user_1 创建 TAL-AMG DSP Sorter NE Team 7725550001 {EMAIL}")
    value = lark.sent[0][1]["elements"][1]["actions"][0]["value"]
    assert b.on_card(_click(value, who="ou_1")).toast.content.startswith("只有发起人")       # someone else's card
    b2, lark2 = _bot(tmp_path, FakeCreateDms(), allowed=["ou_it_member"])
    value["requester"] = "ou_1"                                                               # a forged card for ou_1
    assert "权限" in b2.on_card(_click(value, who="ou_1")).toast.content


def test_create_is_off_by_default_and_never_open_to_everyone(tmp_path):
    assert Config().create.enabled is False
    fake = FakeCreateDms()
    cfg = Config(create=FeatureCfg(False, False, ["oc_1"], []), bot_allowed_open_ids=["ou_1"])
    lark = FakeLark()
    b = StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "c.db")), lark)
    b._handle(CTX, f"@_user_1 创建 TAL-AMG DSP Sorter NE Team 7725550001 {EMAIL}")
    assert lark.replies == ["该功能暂未开通。"] and fake.created == []


def test_create_is_only_for_the_owner_and_the_it_group_not_everyone_in_the_bot_wide_list(tmp_path):
    fake = FakeCreateDms()
    cfg = Config(create=FeatureCfg(True, False, ["oc_any"], []), bot_allowed_open_ids=["ou_boss", "ou_plain", "ou_it1"], owner_open_id="ou_boss",
                 reset_it_chat_ids=["oc_it"], reset_email_domains=["gofo.com"])
    lark = FakeLark()
    lark._members = {"oc_it": {"ou_it1", "ou_it2"}}
    b = StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "it.db")), lark)
    cmd = f"@_user_1 创建 TAL-AMG DSP Sorter NE Team 7725550001 {EMAIL}"
    for who, ok in (("ou_plain", False), ("ou_it1", True), ("ou_it2", True), ("ou_boss", True)):   # ou_it2 is in the IT group only
        lark.sent.clear(); lark.replies.clear()
        b._handle(Ctx(who, "oc_any", "om_" + who), "@_user_1 菜单")
        menu = str(lark.sent[-1][1])
        assert ("创建账号 · Create account" in menu and "创建外部员工" not in menu) == ok, who             # the buttons are shown only to them, in any chat
        lark.sent.clear()
        b._handle(Ctx(who, "oc_any", "om_c" + who), cmd)
        assert bool(lark.sent) == ok and (ok or lark.replies == ["这个功能需要管理员权限。"]), (who, lark.replies)
    assert fake.created == []


def test_post_keywords_match_the_full_post_name_in_any_order():
    from app.features.fleet_add import FleetService
    posts = [(1, "PDA仅签到、签退功能", "a"), (2, "Station Sorter 站点分拣专员", "b"), (3, "Station Sorting Lead 站点分拣组长", "c")]
    dms = NS(group_posts=lambda gid: posts)
    fs = FleetService.__new__(FleetService)
    fs.dms = dms
    g = NS(group_id=1, name="AVP01")
    for typed in ("签到", "签退", "签到 签退", "签到，签退", "签退、签到", "pda 签到"):
        assert fs._find_post(g, typed)[0] == (1, "PDA仅签到、签退功能"), typed
    assert fs._find_post(g, "Station 分拣")[1] is not None                  # sorter + lead: several, never picked silently
    assert fs._find_post(g, "sorter 专员")[0] == (2, "Station Sorter 站点分拣专员")


def test_form_fields_name_country_code_and_optional_email(tmp_path):
    """The card follows the DMS 新增临时工 page: 姓名 + 手机 + 国家编码 + 部门 + 组织 + 岗位 required, 邮箱 optional."""
    fake = FakeCreateDms()
    s, _ = svc(tmp_path, fake)
    out, plan = s.prepare(("7725550001",), ("TAL-AMG", "DSP", "Sorter", "NE", "Team"), "", CTX, name="John Smith", country="1")
    assert out.kind == CONFIRM and (plan.name, plan.country, plan.email) == ("John Smith", "+1", "")     # no mailbox is fine on the form
    out, _ = s.prepare(("7725550001",), ("TAL-AMG", "DSP", "Sorter", "NE", "Team"), "", CTX, name="John", country="USA")
    assert out.kind == INVALID and "国家编码" in out.text
    out, _ = s.prepare(("7725550001", "7725550002"), ("TAL-AMG", "DSP", "Sorter", "NE", "Team"), "", CTX, name="John", country="+1")
    assert out.kind == INVALID and "一个人" in out.text
    res = s.execute(1390, 168, 86, ["7725550001"], "", False, CTX, name="John Smith", country="+1")
    assert res.kind == DONE and "没填邮箱" in res.text and fake.sent == []                           # nothing to mail the password to
    assert fake.created[0]["userName"] == "John Smith" and fake.created[0]["areaCode"] == "+1" and "email" not in fake.created[0]
    res = s.execute(1390, 168, 86, ["7725550002"], EMAIL, False, CTX, name="Ann Lee", country="+1")
    assert fake.created[1]["email"] == EMAIL and fake.sent == [{"email": EMAIL, "userId": "UID2"}]
    from app.features.create_staff import confirm_card
    card = confirm_card(plan, CTX, False, "n")
    text = card["elements"][0]["text"]["content"]
    assert "John Smith" in text and "+1" in text and "没填" in text
    v = card["elements"][1]["actions"][0]["value"]
    assert v["name"] == "John Smith" and v["country"] == "+1"
