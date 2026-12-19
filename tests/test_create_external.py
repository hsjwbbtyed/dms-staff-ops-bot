import json
import sqlite3
from types import SimpleNamespace as NS

import httpx

from app.bot import StaffOpsBot
from app.config import Config, FeatureCfg
from app.core.audit import Audit
from app.core.dms import DmsClient, StaticTokenProvider
from app.core.outcome import CONFIRM, DONE, DRY, ESCALATE, INVALID, NOTFOUND, Ctx
from app.features.create_external import CreateExternalService
from app.features.fleet_add import FleetService
from app.router import CREATE_EXT, route
from tests.helpers import FakeLark, sent_text

CTX = Ctx("ou_1", "oc_1", "om_1")
GROUPS = [{"groupId": 2700, "groupName": "LDJ-M88", "type": 2}, {"groupId": 2701, "groupName": "LDJ-M99", "type": 2},
          {"groupId": 2800, "groupName": "NOPOST-1", "type": 2}]
POSTS = {2700: [(113, "DSP Owner", "000150"), (115, "Driver", "000152")], 2701: [(168, "DSP Sorter", "000210")], 2800: []}
EMAIL = "driver@gmail.com"


class FakeDms:
    def __init__(self, existing=(), add_fails=None, pwd_fails=False):
        self.existing, self.add_fails, self.pwd_fails = set(existing), add_fails, pwd_fails
        self.created, self.sent = [], []

    def handler(self, req: httpx.Request):
        path, ok = req.url.path, (lambda d: httpx.Response(200, json={"code": 200, "data": d}))  # noqa: E731
        body = json.loads(req.content) if req.content else {}
        if path.endswith("/getActiveAuthGroupDropBox"):
            return ok(GROUPS)
        if path.endswith("/listGroupPostLessCurrWeight"):
            return ok([{"postId": p, "postName": n, "postCode": c} for p, n, c in POSTS[int(req.url.params["groupId"])]])
        if path.endswith("/getUserNo"):
            return ok("000002")
        if path.endswith("/internalStaffUserPage/desensitize") or path.endswith("/externalStaffUserPage/desensitize"):
            hit = body.get("phoneNumber") in self.existing
            return ok({"records": [{"userIdStr": "X", "userNo": "000001", "userName": "x", "status": "0"}] if hit else []})
        if path.endswith("/externalStaffUserAdd"):
            if self.add_fails:
                return httpx.Response(200, json={"code": 500, "msg": self.add_fails, "data": None})
            self.created.append(body)
            return ok({"userId": "UID1", "type": "2"})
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
    return CreateExternalService(dms, audit, FleetService(dms, audit, False), dry_run=dry, email_domains=["gofo.com"],
                                 target_email_domains=["gmail.com", "outlook.com"]), tmp_path / "a.db"


def test_router_always_opens_the_card_and_internal_create_is_untouched():
    for t in ("创建外部员工", "@_user_1 新建外部司机", "新建一个外部员工", "create external"):
        assert route(t).feature == CREATE_EXT, t
    assert route("创建 TAL-AMG DSP Sorter NE Team 7725550001 a@gmail.com").feature != CREATE_EXT


def test_prepare_resolves_the_fleet_and_offers_its_posts(tmp_path):
    s, _ = svc(tmp_path, FakeDms())
    out, plan = s.prepare("  John  Smith ", "(772) 555-0001", EMAIL, "ldj-m88", CTX)
    assert out.kind == CONFIRM and plan.name == "John Smith" and plan.phone == "7725550001"
    assert plan.group.group_id == 2700 and [n for _i, n in plan.posts] == ["DSP Owner", "Driver"] and plan.default_post == 115


def test_prepare_refusals_keep_the_reason_and_close_fleet_names(tmp_path):
    s, db = svc(tmp_path, FakeDms(existing=["7725550002"]))
    cases = [(("", "7725550001", EMAIL, "LDJ-M88"), INVALID, "姓名"),
             (("A", "1234", EMAIL, "LDJ-M88"), INVALID, "不像手机号"),
             (("A", "7725550001", "not-an-email", "LDJ-M88"), INVALID, "邮箱"),
             (("A", "7725550001", "not-an-email", "LDJ-M88"), INVALID, "邮箱"),
             (("A", "7725550001", EMAIL, "LDJ-M8"), NOTFOUND, "LDJ-M88"),          # a typo lists the close name
             (("A", "7725550002", EMAIL, "LDJ-M88"), INVALID, "已经有账号"),
             (("A", "7725550001", EMAIL, "NOPOST-1"), INVALID, "没有可以分配的岗位")]
    for args, kind, word in cases:
        out, plan = s.prepare(*args, CTX)
        assert plan is None and out.kind == kind and word in out.text, (args, out)


def test_execute_builds_the_har_body_and_mails_the_password(tmp_path):
    fake = FakeDms()
    s, db = svc(tmp_path, fake)
    out = s.execute(2700, 115, "John Smith", "7725550001", EMAIL, True, False, CTX)
    assert out.kind == DONE and "000002" in out.text and EMAIL in out.text
    assert fake.created == [{"userName": "John Smith", "status": "0", "userMold": "0", "areaCode": "+1", "email": EMAIL,
                             "userNo": "000002", "openLogin": 0, "userType": "01", "isMultiDelivery": 1,
                             "phoneNumber": "7725550001", "baseUserGroupsDTOList": [{"groupId": 2700, "postList": [115]}]}]
    assert fake.sent == [{"email": EMAIL, "userId": "UID1"}]
    events = [r[0] for r in sqlite3.connect(db).execute("select event from audit order by id")]
    assert events == ["attempt", "ok"]                                     # the attempt is logged BEFORE writing


def test_dry_run_existing_phone_and_tampered_values_write_nothing(tmp_path):
    fake = FakeDms(existing=["7725550003"])
    s, _ = svc(tmp_path, fake, dry=True)
    assert s.execute(2700, 115, "A", "7725550001", EMAIL, False, False, CTX).kind == DRY
    s2, _ = svc(tmp_path, fake)
    assert s2.execute(2700, 115, "A", "7725550003", EMAIL, False, False, CTX).kind == INVALID
    assert s2.execute(2700, 999, "A", "7725550001", EMAIL, False, False, CTX).kind == NOTFOUND      # a post that is not that fleet's
    assert s2.execute(2700, 115, "A", "7725550001", "not-an-email", False, False, CTX).kind == INVALID
    assert fake.created == []


def test_dms_refusal_and_mail_failure_reach_the_owner_with_the_facts(tmp_path):
    out = svc(tmp_path, FakeDms(add_fails="手机号已存在"))[0].execute(2700, 115, "A", "7725550001", EMAIL, False, False, CTX)
    assert out.kind == ESCALATE and "手机号已存在" in out.text
    fake = FakeDms(pwd_fails=True)
    out = svc(tmp_path, fake)[0].execute(2700, 115, "A", "7725550001", EMAIL, False, False, CTX)
    assert out.kind == ESCALATE and "已创建" in out.text and "000002" in out.text and len(fake.created) == 1


def _bot(tmp_path, fake, allowed=("ou_1",)):
    cfg = Config(create=FeatureCfg(True, False, ["oc_1"], []), bot_allowed_open_ids=list(allowed), reset_it_open_ids=list(allowed),
                 reset_email_domains=["gofo.com"])
    lark = FakeLark()
    return StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "b.db")), lark), lark


def _click(value, form=None, who="ou_1", chat="oc_1", card="cardX"):
    return NS(event=NS(action=NS(value=value, form_value=form), operator=NS(open_id=who),
                       context=NS(open_chat_id=chat, open_message_id=card)))


def _inputs(card):
    return {e["name"]: e.get("default_value", "") for e in card["elements"][0]["elements"] if e["tag"] == "input"}


def test_bot_flow_form_then_confirm_card_with_post_dropdown(tmp_path):
    fake = FakeDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 创建外部员工")
    (_t, form), = lark.sent
    assert list(_inputs(form)) == ["name", "phone", "email", "fleet", "post"]
    submit = form["elements"][0]["elements"][-1]["value"]
    assert submit["act"] == "ext_form"
    assert b.on_card(_click(submit, {"name": "A", "phone": "", "email": EMAIL, "fleet": "x", "post": "Driver"}, who="ou_1")).toast.content.startswith("请填写")
    assert b.on_card(_click(submit, {"name": "A", "phone": "7725550001", "email": EMAIL, "fleet": "LDJ-M8", "post": "Driver"}, who="ou_evil")).toast.content.startswith("只有发起人")
    # a typo: the form comes back, everything typed kept, with the close name in the note
    b.on_card(_click(submit, {"name": "John Smith", "phone": "7725550001", "email": EMAIL, "fleet": "LDJ-M8", "post": "Driver"}))
    b._slow_pool.shutdown(wait=True)
    back = lark.sent[-1][1]
    assert _inputs(back) == {"name": "John Smith", "phone": "7725550001", "email": EMAIL, "fleet": "LDJ-M8", "post": "Driver"}
    assert "LDJ-M88" in back["elements"][1]["elements"][0]["content"] and fake.created == []
    b2, lark2 = _bot(tmp_path, fake)
    b2.on_card(_click(submit, {"name": "John Smith", "phone": "7725550001", "email": EMAIL, "fleet": "ldj-m88", "post": "Driver"}))
    b2._slow_pool.shutdown(wait=True)
    card = lark2.sent[-1][1]
    assert card["header"]["title"]["content"] == "创建外部员工" and fake.created == []
    form_els = card["elements"][1]["elements"]
    post = next(e for e in form_els if e.get("name") == "post")
    assert [o["text"]["content"] for o in post["options"]] == ["DSP Owner", "Driver"] and post["initial_option"] == "115"
    confirm = form_els[-1]["value"]
    assert confirm["act"] == "create_ext" and confirm["qid"] == "om_1"          # the 完成 emoji goes on the ORIGINAL message that asked (the form carries its id), not on the form card
    cancel = card["elements"][2]["actions"][0]["value"]
    assert cancel["of"] == "create_ext" and cancel["kid"] == confirm["nonce"]
    assert b2.on_card(_click(confirm, {"post": "115", "multi": "0"}, who="ou_evil")).toast.content.startswith("只有发起人")
    assert "处理中" in b2.on_card(_click(confirm, {"post": "113", "multi": "1"})).toast.content
    b2._pool.shutdown(wait=True)
    assert len(fake.created) == 1 and fake.created[0]["isMultiDelivery"] == 1
    assert fake.created[0]["baseUserGroupsDTOList"] == [{"groupId": 2700, "postList": [113]}]       # the picked post, not the default
    assert "已创建外部员工 John Smith" in sent_text(lark2.sent[-1])
    assert "已处理过" in b2.on_card(_click(confirm, {"post": "113", "multi": "1"})).toast.content and len(fake.created) == 1


def test_a_post_that_is_not_that_fleets_is_refused_and_cancel_creates_nothing(tmp_path):
    fake = FakeDms()
    b, lark = _bot(tmp_path, fake)
    ctx = CTX
    out, plan = b.create_ext.prepare("A", "7725550001", EMAIL, "LDJ-M88", ctx)
    from app.features.create_external import confirm_card
    card = confirm_card(plan, ctx, False, "n1", 9_999_999_999)
    confirm = card["elements"][1]["elements"][-1]["value"]
    b.on_card(_click({**confirm, "ts": 9_999_999_999}, {"post": "168", "multi": "0"}))       # 168 belongs to LDJ-M99
    b._pool.shutdown(wait=True)
    assert fake.created == [] and "已不存在" in sent_text(lark.sent[-1])
    b2, lark2 = _bot(tmp_path, fake)
    cancel = card["elements"][2]["actions"][0]["value"]
    assert b2.on_card(_click(cancel)).toast.type != "error"
    b2._pool.shutdown(wait=True)
    assert b2.on_card(_click({**confirm, "ts": 9_999_999_999}, {"post": "115", "multi": "0"})).toast.content in ("这个请求已经取消，没有执行。", "已处理过，请勿重复点击。")
    assert fake.created == []


def test_access_is_it_and_owner_only_like_the_other_create(tmp_path):
    fake = FakeDms()
    b, lark = _bot(tmp_path, fake, allowed=["ou_it_member"])
    b._handle(CTX, "@_user_1 创建外部员工")                                    # ou_1 is not on the list
    assert lark.replies == ["这个功能需要管理员权限。"] and not lark.sent
    cfg = Config(create=FeatureCfg(False, False, ["oc_1"], []), bot_allowed_open_ids=["ou_1"])
    lark2 = FakeLark()
    b2 = StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "c.db")), lark2)
    b2._handle(CTX, "@_user_1 创建外部员工")
    assert lark2.replies == ["该功能暂未开通。"] and not lark2.sent
    b3, lark3 = _bot(tmp_path, fake)                                           # a forged form submit from someone not allowed
    sub = {"act": "ext_form", "requester": "ou_9"}
    assert b3.on_card(_click(sub, {"name": "A", "phone": "7725550001", "email": EMAIL, "fleet": "LDJ-M88", "post": "Driver"}, who="ou_9")).toast.content
    assert fake.created == [] and not lark3.sent


def _wait(cond, secs=3.0):
    import time
    end = time.time() + secs
    while not cond() and time.time() < end:
        time.sleep(0.02)
    assert cond()


def test_menu_has_one_create_button_a_dropdown_picks_the_type_and_opens_that_form(tmp_path):
    b, lark = _bot(tmp_path, FakeDms())
    b._handle(CTX, "@_user_1 菜单")
    labels = [e["actions"][0]["text"]["content"] for e in lark.sent[0][1]["elements"] if e["tag"] == "action"]
    assert sum("创建" in x for x in labels) == 1 and "创建账号 · Create account" in labels            # one button, not three
    btn = next(e["actions"][0] for e in lark.sent[0][1]["elements"] if e["tag"] == "action" and "创建账号" in e["actions"][0]["text"]["content"])
    assert "选类别" in b.on_card(_click(btn["value"])).toast.content
    _wait(lambda: len(lark.sent) >= 2)
    hub = lark.sent[-1][1]
    pick = next(e["actions"][0] for e in hub["elements"] if e["tag"] == "action")
    assert pick["tag"] == "select_static" and [o["value"] for o in pick["options"]] == ["temp", "emp", "ext"]
    assert "临时工" in str(hub) and "内部员工（正式）" in str(hub) and "外部员工（司机）" in str(hub)

    def choose(opt, who="ou_1"):
        ev = _click(pick["value"], who=who)
        ev.event.action.option = opt
        return b.on_card(ev)
    assert choose("ext", who="ou_evil").toast.content.startswith("只有发起人")
    assert choose("nope").toast.content == "未知类别"
    n = len(lark.sent)
    assert "卡片里填写" in choose("ext").toast.content
    _wait(lambda: len(lark.sent) > n)
    assert list(_inputs(lark.sent[n][1])) == ["name", "phone", "email", "fleet", "post"]
    assert "创建外部员工" in b._help("ou_1")


def test_external_email_domain_is_not_restricted_but_format_is_checked(tmp_path):
    s, _ = svc(tmp_path, FakeDms())
    out, plan = s.prepare("A", "7725550001", "Operations@northroutegroupllc.com", "LDJ-M88", CTX)
    assert out.kind == CONFIRM and plan.email == "Operations@northroutegroupllc.com"
    assert s.prepare("A", "7725550001", "no-at-sign", "LDJ-M88", CTX)[0].kind == INVALID


def test_post_typed_is_resolved_and_a_typo_gets_close_names(tmp_path):
    s, _ = svc(tmp_path, FakeDms())
    out, plan = s.prepare("A", "7725550001", "a@b.com", "LDJ-M88", CTX, post_text="dsp owner")
    assert out.kind == CONFIRM and plan.default_post == 113
    out, plan = s.prepare("A", "7725550001", "a@b.com", "LDJ-M88", CTX, post_text="Drivr")
    assert plan is None and out.kind == NOTFOUND and "你是不是想写：Driver" in out.text


def test_new_temp_worker_or_driver_wording_opens_the_create_form_and_is_not_an_add_post_error(tmp_path):
    from app.router import CREATE, CREATE_EXT, route
    for t in ("新增临时工", "添加临时工账号", "新增一个临时员工", "新建临时工"):
        assert route("@_user_1 " + t).feature == CREATE, t
    for t in ("新增司机", "新增外部员工", "添加外部员工账号"):
        assert route("@_user_1 " + t).feature == CREATE_EXT, t
    assert route("@_user_1 添加 7725550001 LDJ-M88 driver").feature == "fleet_add"        # a post for a driver is still a post
    b, lark = _bot(tmp_path, FakeDms())
    b._handle(CTX, "@_user_1 新增司机")
    assert len(lark.sent) == 1 and "外部员工" in str(lark.sent[0][1])                          # the form card (the fake's send() returns None)
    b._handle(Ctx("ou_1", "oc_1", "om_2"), "@_user_1 新增临时工")
    b._slow_pool.shutdown(wait=True)
    assert not [r for r in lark.replies if "没有识别到手机号" in r]


def test_opening_a_form_gets_the_got_it_emoji_and_the_original_message_keeps_the_id_for_done(tmp_path):
    b, lark = _bot(tmp_path, FakeDms())
    b._handle(CTX, "@_user_1 创建外部员工")
    assert lark.reaction_emojis == ["Get"] and lark.reactions == ["om_1"]               # opened a form: 收到, not 完成
    submit = lark.sent[0][1]["elements"][0]["elements"][-1]["value"]
    assert submit["qid"] == "om_1"
    from app.config import Config
    assert Config().ack_emoji == "Get" and Config().done_emoji == "DONE"
