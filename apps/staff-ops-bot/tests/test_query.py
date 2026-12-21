import json
import time
from types import SimpleNamespace as NS

import httpx

from app.bot import StaffOpsBot
from app.config import Config, FeatureCfg
from app.core.audit import Audit
from app.core.dms import DmsClient, StaticTokenProvider
from app.core.outcome import DONE, ESCALATE, INVALID, NOTFOUND, Ctx
from app.features.query import QueryService
from app.router import QUERY, route
from tests.helpers import FakeLark
from tests.test_menu_grant import SYSTEMS, TREE

CTX = Ctx("ou_1", "oc_1", "om_1")
GROUPS = [{"groupId": 118, "groupName": "LDJ01", "type": 3},          # 站点: type 3, 车队: type 2 (as in the real tree)
          {"groupId": 158, "groupName": "LDJ-M88", "type": 2}]


class FakeQueryDms:
    """External driver 7725550001 (a 车队 + posts), internal temp worker 7725550002 (site + menus), a fuzzy neighbour."""

    def __init__(self, menus=None, menu_shape="ids", fail_menus=False, unknown_phone_in_detail=False):
        self.menus = [16790, 16789, 16305] if menus is None else menus
        self.menu_shape, self.fail_menus, self.tree_calls = menu_shape, fail_menus, 0
        self.neighbour = unknown_phone_in_detail

    def handler(self, req: httpx.Request):
        path, ok = req.url.path, (lambda d: httpx.Response(200, json={"code": 200, "data": d}))  # noqa: E731
        body = json.loads(req.content) if req.content else {}
        if path.endswith("/getActiveAuthGroupDropBox"):
            return ok(GROUPS)
        if path.endswith("/getMenuSystemType"):
            return ok(SYSTEMS)
        if "/getTreeList/" in path:
            self.tree_calls += 1
            return ok(TREE if path.endswith("/4") else [])
        if path.endswith("/listGroupPostLessCurrWeight"):
            return ok([{"postId": 115, "postName": "Driver", "postCode": "c"},
                       {"postId": 151, "postName": "DSP Driver Lead", "postCode": "d"},
                       {"postId": 259, "postName": "站点路区集包", "postCode": "e"}])
        if path.endswith("/externalStaffUserPage/desensitize"):
            recs = [{"userIdStr": "E1", "userNo": "496358", "userName": "***** test", "groupNames": "LDJ-M88",
                     "postName": "Driver", "status": "0"}] if (
                body["phoneNumber"] == "7725550001" or body.get("exactUserName") in ("Reset Test", "Ghost")) else []
            return ok({"records": recs})
        if path.endswith("/internalStaffUserPage/desensitize"):
            recs = []
            if body["phoneNumber"] == "7725550002" or (body.get("userName") and body["userName"] in "李小红"):
                recs.append({"userIdStr": "I1", "userId": 2002, "userNo": "2002", "userName": "李**", "jobNumber": "2002",
                             "groupNames": "LDJ01", "status": "0", "userMold": "1"})
            if self.neighbour and body["phoneNumber"] == "7725550001":
                recs.append({"userIdStr": "I9", "userId": 2009, "userNo": "2009", "userName": "别**", "jobNumber": "2009",
                             "groupNames": "X", "status": "0", "userMold": "0"})
            return ok({"records": recs})
        if path.endswith("/getUserDetail"):
            if body["userIdStr"] == "E1":
                return ok({"userName": "reset test", "phoneNumber": "7725550001", "status": "0", "userNo": "496358", "userMold": "0",
                           "baseUserGroupsInfoVOS": [{"groupId": 158, "postList": [115, 151]}]})
            if body["userIdStr"] == "I9":
                return ok({"phoneNumber": "9999999999", "status": "0", "userNo": "2009", "baseUserGroupsInfoVOS": []})
            return ok({"userName": "李小红", "phoneNumber": "7725550002", "status": "0", "userNo": "2002", "userMold": "1",
                       "baseUserGroupsInfoVOS": [{"groupId": 118, "postList": [259]}]})
        if path.endswith("/getUserBindMenu"):
            if self.fail_menus:
                return httpx.Response(200, json={"code": 500, "msg": "boom", "data": None})
            return ok([{"menuId": m} if self.menu_shape == "dicts" else m for m in self.menus])
        return httpx.Response(404)

    def client(self):
        return DmsClient("https://x/prod-api", "tag", StaticTokenProvider("t"), transport=httpx.MockTransport(self.handler))


def svc(tmp_path, fake):
    return QueryService(fake.client(), Audit(str(tmp_path / "a.db")))


def text_of(card):
    return "\n".join(e.get("text", {}).get("content", "") for e in card["elements"])


def test_router_query_words_and_precedence():
    for w in ("查询", "查看", "查一下", "query"):
        r = route(f"@_user_1 {w} 7725550001")
        assert (r.feature, r.phone) == (QUERY, "7725550001"), w
    assert route("@_user_1 7725550001 查询").feature == QUERY
    assert route("@_user_1 查询").phone is None                                       # still routes: asks for a phone
    assert route("@_user_1 重置 7725550001").feature != QUERY                         # other commands keep their words
    assert route("@_user_1 离职 7725550001").feature != QUERY
    assert route("@_user_1 加权限 站点PDA 查看 7725550001").feature == "menu_grant"     # a menu called 查看 is not a query
    assert route("@_user_1 添加 7725550001 LDJ-M88 揽收查看").feature == "fleet_add"
    assert route("@_user_1 你好") is None


def test_external_driver_card_shows_organisations_and_posts(tmp_path):
    out, card = svc(tmp_path, FakeQueryDms()).run("7725550001", CTX)
    t = text_of(card)
    assert out.kind == DONE and card["header"]["template"] == "blue" and all(e["tag"] != "action" for e in card["elements"])
    assert "外部员工（司机）" in t and "员工ID**：496358" in t and "状态**：在职" in t
    assert "reset test" in t and "手机**：7725550001" in t and "*****" not in t and "772***" not in t        # nothing masked
    assert "· 车队 LDJ-M88：Driver、DSP Driver Lead" in t and "菜单权限" not in t     # drivers have no menu section


def test_internal_staff_card_points_to_the_menu_button_and_has_one_button_per_internal_person(tmp_path):
    out, card = svc(tmp_path, FakeQueryDms()).run("7725550002", CTX)
    t = text_of(card)
    assert "内部员工" in t and "类型**：临时工" in t and "· 站点 LDJ01：站点路区集包" in t
    assert "点下面的按钮查看（业务系统 / 站点PDA）" in t and "站点签入" not in t          # the tree is NOT dumped on the first card
    btn, = [a for e in card["elements"] if e["tag"] == "action" for a in e["actions"]]
    assert btn["value"]["act"] == "query_menus" and btn["value"]["uid"] == "I1" and btn["value"]["requester"] == CTX.requester
    out, card = svc(tmp_path, FakeQueryDms()).run("7725550001", CTX)                    # a driver: no menus, no button
    assert not any(e["tag"] == "action" for e in card["elements"])


def test_menu_view_shows_the_ticked_tree_of_the_two_systems(tmp_path):
    # 入库 has 3 children: 集包签入(leaf), 站点签入(leaf), 到达 -> 一键卸车. ticked: 站点签入 + 一键卸车 (partial), 站点揽收 fully
    fake = FakeQueryDms(menus=[16790, 16805, 16306])
    s = svc(tmp_path, fake)
    (l1, t1), (l2, t2) = s.menus_view("I1")
    assert (l1, l2) == ("业务系统", "站点PDA") and t1 == "无"
    assert "☑ 站点揽收（全部 1 项）" in t2 and "◪ 入库（2/3）" in t2 and "　☑ 站点签入" in t2
    assert "　◪ 到达" not in t2 and "　☑ 到达（全部 1 项）" in t2 and "集包签入\n" not in t2.split("入库")[1]
    card = s.menus_card("I1", "2002")
    assert "菜单权限 · 2002" in card["header"]["title"]["content"]
    assert s.menus_view("I1")[1][1] == t2                                                # stable


def test_menu_view_read_failure_says_so(tmp_path):
    (label, text), = svc(tmp_path, FakeQueryDms(fail_menus=True)).menus_view("I1")
    assert "读取失败" in text


def test_menu_button_is_requester_only_and_goes_through_access(tmp_path):
    cfg = Config(query=FeatureCfg(True, False, ["oc_1"], []), bot_allowed_open_ids=["ou_1"])
    lark = FakeLark()
    b = StaffOpsBot(cfg, FakeQueryDms().client(), Audit(str(tmp_path / "m.db")), lark)
    got = []
    b._submit = lambda pool, fn, *a: got.append(a)
    from types import SimpleNamespace as NS
    val = {"act": "query_menus", "requester": "ou_1", "uid": "I1", "who": "2002", "ts": int(time.time())}
    ev = lambda who, chat="oc_1": NS(event=NS(action=NS(value=val, form_value=None), operator=NS(open_id=who),
                                              context=NS(open_chat_id=chat, open_message_id="c")))
    assert "发起人" in b.on_card(ev("ou_2")).toast.content and not got                    # somebody else
    assert b.on_card(ev("ou_1", "oc_other")).toast.type == "error" and not got            # a chat the feature is not open in
    assert b.on_card(ev("ou_1")).toast.type == "info" and got                             # the asker
    assert b.on_card(ev("ou_1")).toast.type == "info" and len(got) == 1                   # a second click does not send a second card
    b._send_query_menus("oc_1", "m", "ou_1", "I1", "2002")
    assert lark.sent[-1][1]["header"]["title"]["content"] == "菜单权限 · 2002"


def test_fuzzy_neighbour_with_another_phone_is_not_shown(tmp_path):
    out, card = svc(tmp_path, FakeQueryDms(unknown_phone_in_detail=True)).run("7725550001", CTX)
    t = text_of(card)
    assert "员工ID**：496358" in t and "2009" not in t and "查到 1 人" in out.text


def test_not_found_invalid_and_dms_errors(tmp_path):
    s = svc(tmp_path, FakeQueryDms())
    assert s.run("7725550009", CTX)[0].kind == NOTFOUND
    assert s.run("123", CTX)[0].kind == INVALID and s.run(None, CTX)[0].kind == INVALID
    from app.core.dms import DmsError
    s.dms.search_external_by_phone = lambda p: (_ for _ in ()).throw(DmsError(500, "boom"))
    assert s.run("7725550001", CTX)[0].kind == ESCALATE


def _bot(tmp_path, fake, allowed=(), chats=("oc_1",)):
    cfg = Config(query=FeatureCfg(True, True, list(chats), []), bot_allowed_open_ids=list(allowed))
    lark = FakeLark()
    return StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "b.db")), lark), lark


def test_bot_replies_with_a_card_and_audits(tmp_path):
    b, lark = _bot(tmp_path, FakeQueryDms())
    b._handle(CTX, "@_user_1 查询 7725550001")
    (msg_type, card), = lark.sent
    assert msg_type == "interactive" and "车队 LDJ-M88" in text_of(card) and lark.replies == []
    import sqlite3
    ev = sqlite3.connect(str(tmp_path / "b.db")).execute("select event,target_user_no from audit").fetchall()
    assert ("queried", "496358") in ev


def test_bot_query_not_found_goes_to_the_requester_without_pinging_the_owner(tmp_path):
    b, lark = _bot(tmp_path, FakeQueryDms())
    b._handle(CTX, "@_user_1 查询 7725550009")
    assert "不存在" in lark.replies[-1] and lark.sent == [] and lark.owner == []
    b._handle(Ctx("ou_1", "oc_1", "om_2"), "@_user_1 查询")
    assert lark.sent[-1][0] == "interactive" and "查询某人" in str(lark.sent[-1][1])        # bare 查询 opens the query form


def test_bot_query_goes_through_whitelists(tmp_path):
    b, lark = _bot(tmp_path, FakeQueryDms(), allowed=["ou_other"])
    b._handle(CTX, "@_user_1 查询 7725550001")
    assert "没有使用" in lark.replies[-1] and lark.sent == []
    b, lark = _bot(tmp_path, FakeQueryDms(), chats=())                                # not whitelisted anywhere: refused
    b._handle(CTX, "@_user_1 查询 7725550001")
    assert "尚未配置允许的群" in lark.replies[-1] and lark.sent == []


def test_lone_cha_is_a_query_word_but_not_inside_a_word():
    for t in ("查 1121202600", "查1121202600", "@_user_1 查 1121202600", "1121202600 查"):
        r = route(t)
        assert (r.feature, r.phone) == (QUERY, "1121202600"), t
    assert route("检查 1121202600") is None and route("排查1121202600") is None        # 查 inside a word
    assert route("@_user_1 重置 1121202600").feature != QUERY


def test_masked_number_is_not_taken_as_a_phone(tmp_path):
    r = route("查112***2600")
    assert r.feature == QUERY and r.phone is None                                        # not '2600'
    b, lark = _bot(tmp_path, FakeQueryDms())
    b._handle(CTX, "@_user_1 查112***2600")
    assert "没有识别到手机号" in lark.replies[-1] and "脱敏" not in lark.replies[-1] and lark.sent == []


def test_more_query_words():
    for w in ("select", "SELECT", "search", "find", "lookup", "搜", "搜索", "查找", "检索", "看看", "看下", "查"):
        r = route(f"@_user_1 {w} 1121202600")
        assert (r.feature, r.phone) == (QUERY, "1121202600"), w
    assert route("@_user_1 select 1121202600").feature == QUERY
    assert route("@_user_1 重置 1121202600").feature != QUERY and route("@_user_1 离职 1121202600").feature != QUERY
    assert route("@_user_1 添加 1121202600 LDJ-M88 driver").feature == "fleet_add"


def test_phone_numbers_with_spaces_dashes_and_parentheses_work_everywhere():
    for t in ("查 112 120 2600", "查 (112) 120-2600", "查 +1 112-120-2600", "查 1 112 120 2600", "查 112.120.2600"):
        assert route(t).phone == "1121202600", t
    for t in ("添加 772 555 0001 LDJ-M88 driver", "添加 (772) 555-0001, LDJ-M88, driver", "添加 LDJ-M88 driver +1 772-555-0001"):
        r = route(t)
        assert r.feature == "fleet_add" and r.phone == "7725550001" and sorted(r.words) == ["LDJ-M88", "driver"], t
    r = route("移除 772 555 0001 LDJ-M88 DSP Driver Lead")
    assert r.feature == "fleet_remove" and r.phone == "7725550001" and r.words == ("LDJ-M88", "DSP", "Driver", "Lead")
    r = route("加权限 站点PDA 站点签入 772 555 0001, (772) 555-0002 7725550003")
    assert r.feature == "menu_grant" and r.phones == ("7725550001", "7725550002", "7725550003") and r.rest == "站点PDA 站点签入"
    # lists of plain numbers are not merged into one
    assert route("添加 7725550001 7725550002 LDJ-M88 driver").phones == ("7725550001", "7725550002")
    assert route("查 112***2600").phone is None


def test_query_card_has_one_field_per_line(tmp_path):
    out, card = svc(tmp_path, FakeQueryDms()).run("7725550002", CTX)
    t = text_of(card)
    for line in ("**姓名**：李小红", "**工号**：2002", "**手机**：7725550002", "**状态**：在职", "**类型**：临时工"):
        assert line in t.split("\n"), line
    assert "　**" not in t and "**　" not in t                            # no bold next to a full-width space


def test_a_mention_ending_in_1_never_merges_with_the_number():
    for t in ("@_user_1 1121202600 a@gofo.com 重置", "@_user_1 1121202600 查", "@_user_11 112 120 2600 查询",
              "@_user_1 添加 1121202600 LDJ-M88 driver"):
        r = route(t)
        assert r is not None and r.phone == "1121202600", t


def test_menus_without_a_name_are_grouped_under_their_parent_menu(tmp_path):
    fake = FakeQueryDms(menus=[16790])
    s = svc(tmp_path, fake)
    fake_items = [{"menuId": 16790, "systemType": 4}, {"menuId": 99999, "systemType": 4, "parentNode": 16790},
                  {"menuId": 99998, "systemType": 4, "parentNode": 16790}, {"menuId": 88888, "systemType": 7}]
    s.dms.user_bind_menus = lambda uid: fake_items
    text = s._menus_text("U1")
    assert "另有 3 项没有名称" in text and "「入库/站点签入」下 2 项" in text and "系统 7 1 项" in text


def test_query_by_driver_name_finds_exact_names_only_and_never_shows_a_record_the_server_should_not_have_returned(tmp_path):
    for t in ("查名字 Reset Test", "查司机姓名 Reset Test", "按名字查 Reset Test", "find name Reset Test", "query name: Reset Test"):
        r = route("@_user_1 " + t)
        assert r.feature == QUERY and r.name == "Reset Test" and r.phone is None, t
    assert route("@_user_1 查 7725550001").name == "" and route("@_user_1 查车队 LDJ-M88").feature != QUERY
    s = svc(tmp_path, FakeQueryDms())
    out, card = s.run_name("Reset Test", CTX)
    assert out.kind == DONE and "496358" in str(card) and "7725550001" in str(card) and "员工ID" in str(card)
    s.dms.search_external_by_name = lambda n: s.dms.search_external_by_phone("7725550001")      # DMS matched it loosely: the name check is ours
    assert s.run_name("RESET test", CTX)[0].kind == DONE          # case does not matter
    out, card = s.run_name("Ghost", CTX)                          # the fake returns E1 whatever the filter says: its own name differs
    assert out.kind == NOTFOUND and card is None and "Ghost" in out.text
    assert s.run_name("A", CTX)[0].kind == INVALID


def test_query_by_name_goes_through_the_bot_and_the_access_checks(tmp_path):
    cfg = Config(query=FeatureCfg(True, False, ["oc_1"], []), bot_allowed_open_ids=["ou_1"])
    lark = FakeLark()
    b = StaffOpsBot(cfg, FakeQueryDms().client(), Audit(str(tmp_path / "n.db")), lark)
    b._handle(CTX, "@_user_1 查名字 Reset Test")
    (_t, card), = lark.sent
    assert "496358" in str(card)
    b._handle(Ctx("ou_stranger", "oc_1", "om_2"), "@_user_1 查名字 Reset Test")
    assert len(lark.sent) == 1                                  # not on the bot-wide list: nothing


def test_which_dsp_does_this_number_belong_to(tmp_path):
    b, lark = _bot(tmp_path, FakeQueryDms())
    b._handle(CTX, "@_user_1 what DSP do 7725550001 belong to ?")
    (msg_type, card), = lark.sent
    t = text_of(card)
    assert msg_type == "interactive" and card["header"]["title"]["content"] == "DSP 归属"
    assert "所属 DSP（车队）" in t and "LDJ-M88" in t and "Driver、DSP Driver Lead" in t
    lark.sent.clear()
    b._handle(Ctx("ou_1", "oc_1", "om_2"), "@_user_1 7725550001属于哪个DSP？")             # glued to the words, Chinese
    assert "LDJ-M88" in text_of(lark.sent[-1][1])
    lark.sent.clear()
    b._handle(Ctx("ou_1", "oc_1", "om_3"), "@_user_1 7725550002 是哪个车队的")             # an internal employee has none
    assert "没有 DSP" in text_of(lark.sent[-1][1])
    b._handle(Ctx("ou_1", "oc_1", "om_4"), "@_user_1 7725550009 属于哪个DSP")
    assert "没查到" in lark.replies[-1]


def test_dsp_question_goes_through_whitelists_and_does_not_hijack_add_commands(tmp_path):
    b, lark = _bot(tmp_path, FakeQueryDms(), allowed=["ou_other"])
    b._handle(CTX, "@_user_1 what DSP do 7725550001 belong to ?")
    assert "没有使用" in lark.replies[-1] and lark.sent == []
    r = route("添加 7725550001 LDJ-M88 driver")
    assert r.feature != QUERY and not r.dsp


def test_query_by_name_also_searches_internal_staff_by_a_part_of_the_name(tmp_path):
    s = svc(tmp_path, FakeQueryDms())
    out, card = s.run_name("小红", CTX)                                        # a part of an internal employee's name
    assert out.kind == DONE and "2002" in str(card) and "内部" in str(card)
    out, card = s.run_name("李小红", CTX)
    assert out.kind == DONE and "7725550002" in str(card)
    out, card = s.run_name("红小", CTX)                                        # DMS returns him, his real name does not contain 红小 as typed: tokens decide
    assert out.kind == NOTFOUND
    out, card = s.run_name("Reset Test", CTX)                                 # external keeps working (exact full name)
    assert out.kind == DONE and "496358" in str(card)


def test_plain_name_questions_are_names_but_organisations_and_numbers_are_not():
    for t in ("查 John Smith", "find Maria Lopez", "谁是 John Smith", "search John Smith"):
        r = route("@_user_1 " + t)
        assert r.feature == QUERY and r.name == t.split(" ", 1)[1], t
    for t in ("查 LDJ-M88", "查 7725550001", "find fleet abc def", "查车队 LDJ M88", "查 IAH-TOS"):
        r = route("@_user_1 " + t)
        assert not (r and r.name), t


def test_chinese_names_and_the_query_form_and_help_mention_names():
    from app.router import HELP_EN, HELP_LINES, MENU_FORMS
    for t, n in (("查 李小红", "李小红"), ("谁是张三", "张三"), ("搜索 王小明", "王小明")):
        r = route("@_user_1 " + t)
        assert r.feature == QUERY and r.name == n, t
    for t in ("查 车队", "查 帮助", "查 菜单", "查 站点"):
        assert not route("@_user_1 " + t).name, t
    title, fields, template = MENU_FORMS["query"]
    assert "姓名" in fields[0][1] and "name" in fields[0][1] and "John Smith" in fields[0][2] and template == "查 {id}"
    assert "查 <姓名>" in HELP_LINES["query"] and "name" in HELP_EN["query"]
