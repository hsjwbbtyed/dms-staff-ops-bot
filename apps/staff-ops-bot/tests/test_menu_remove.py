"""减菜单权限 (userBindMenu replaces the whole list, as in the HAR) and 撤回 of a 加菜单权限. Fictitious numbers only."""
import sqlite3

from app.bot import StaffOpsBot
from app.config import Config, FeatureCfg
from app.core.audit import Audit
from app.core.outcome import CONFIRM, DONE, DRY, INVALID, NOOP, Ctx
from app.router import FLEET_REMOVE, GRANT, UNDO, route
from tests.helpers import FakeLark, sent_text
from tests.test_menu_grant import FakeMenuDms, _click, svc

CTX = Ctx("ou_1", "oc_1", "om_1")
PRIV = Ctx("ou_1", "oc_1", "om_9", private=True)


def item(mid, st=4, parent=None):
    d = {"menuId": mid, "userId": 1, "systemType": st}
    if parent is not None:
        d["parentNode"] = parent
    return d


def ids(fake, u):
    return sorted(i["menuId"] for i in fake.items[u])


def test_router_remove_words():
    for text in ("减权限 7725550001 站点签入", "删权限 7725550001 站点签入", "取消权限 7725550001 站点签入",
                 "remove menu 7725550001 站点签入", "revoke permission 7725550001 站点签入", "撤销权限 7725550001 站点签入",
                 "站点签入 减菜单权限 7725550001"):
        r = route("@_user_1 " + text)
        assert (r.feature, r.remove, r.phones, r.rest) == (GRANT, True, ("7725550001",), "站点签入"), text
    assert route("@_user_1 加权限 7725550001 站点签入").remove is False
    assert route("@_user_1 撤销 7725550001").feature == UNDO               # the DMS undo is untouched
    assert route("@_user_1 撤回").feature == UNDO
    assert route("@_user_1 移除 7725550001 DFW01 Driver").feature == FLEET_REMOVE


def test_adding_keeps_every_existing_menu_because_the_endpoint_replaces_the_list(tmp_path):
    fake = FakeMenuDms()
    fake.items["P1"] = [item(5000, st=2), item(16305), item(16306, parent=16305)]
    out = svc(tmp_path, fake)[0].execute(None, 4, 16790, False, CTX, ("7725550001",))
    assert out.kind == DONE
    assert {5000, 16305, 16306, 16790, 16789} <= set(ids(fake, "P1"))
    assert [i["systemType"] for i in fake.items["P1"] if i["menuId"] == 5000] == [2]


def test_remove_only_that_menu_and_prunes_an_ancestor_left_empty(tmp_path):
    fake = FakeMenuDms()
    fake.items["P1"] = [item(16790, parent=16789), item(16816, parent=16789), item(16789), item(5000, st=2)]
    fake.items["P2"] = [item(16790, parent=16789), item(16789), item(5000, st=2)]
    s, db = svc(tmp_path, fake)
    out = s.execute(None, 4, 16790, False, CTX, ("7725550001", "7725550002", "7725550007"), remove=True)
    assert out.kind == DONE and "已移除 2 人" in out.text and "1 人本来就没有该权限" in out.text
    assert ids(fake, "P1") == [5000, 16789, 16816]          # a sibling is left, so the parent stays
    assert ids(fake, "P2") == [5000]                          # parent had no other child: gone, other system untouched
    assert fake.binds[-1]["userIdStr"] == "P2" and fake.binds[-1]["list"] == [item(5000, st=2)]
    rows = sqlite3.connect(db).execute("select feature, event from audit where event in ('attempt','ok')").fetchall()
    assert rows.count(("menu_remove", "attempt")) == 2 and rows.count(("menu_remove", "ok")) == 2


def test_remove_takes_the_sub_menus_too_and_noop_when_not_held(tmp_path):
    fake = FakeMenuDms()
    fake.items["P1"] = [item(16805, parent=16791), item(16791, parent=16789), item(16790, parent=16789), item(16789)]
    s, _ = svc(tmp_path, fake)
    out = s.execute(None, 4, 16791, False, CTX, ("7725550001",), remove=True)          # 到达 + 一键卸车
    assert out.kind == DONE and ids(fake, "P1") == [16789, 16790]
    n = len(fake.binds)
    out = s.execute(None, 4, 16791, False, CTX, ("7725550001",), remove=True)
    assert out.kind == NOOP and "1 人本来就没有该权限" in out.text and len(fake.binds) == n


def test_remove_dry_run_and_needs_numbers(tmp_path):
    fake = FakeMenuDms()
    fake.items["P1"] = [item(16790, parent=16789), item(16789)]
    s, _ = svc(tmp_path, fake, dry=True)
    out = s.execute(None, 4, 16790, True, CTX, ("7725550001",), remove=True)
    assert out.kind == DRY and fake.binds == [] and ids(fake, "P1") == [16789, 16790]
    assert s.prepare("DFW01", "站点签入", CTX, remove=True)[0].kind == INVALID        # no batch-by-site removal
    out, plan = s.prepare("", "站点签入", CTX, phones=("7725550001",), remove=True)
    assert out.kind == CONFIRM and plan.target.menu_id == 16790


def test_remove_refuses_to_write_when_the_current_list_is_not_understood(tmp_path):
    fake = FakeMenuDms()
    fake.items["P1"] = [{"menuId": 16790}]                    # no systemType: cannot be rebuilt faithfully
    out = svc(tmp_path, fake)[0].execute(None, 4, 16790, False, CTX, ("7725550001",), remove=True)
    assert fake.binds == [] and out.kind != DONE


def _bot(tmp_path, fake, allowed=()):
    cfg = Config(grant=FeatureCfg(True, False, ["oc_1"], ["ou_1"]), fleet=FeatureCfg(True, False, ["oc_1"], []), bot_allowed_open_ids=list(allowed))
    lark = FakeLark()
    return StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "b.db")), lark), lark


def test_bot_remove_card_click_and_access(tmp_path):
    fake = FakeMenuDms()
    fake.items["P1"] = [item(16790, parent=16789), item(16789)]
    b, lark = _bot(tmp_path, fake)
    b._handle(PRIV, "@_user_1 减权限 7725550001 站点签入")
    (kind, card), = lark.sent
    assert kind == "interactive" and fake.binds == [] and card["header"]["title"]["content"] == "减菜单权限"
    value = card["elements"][1]["actions"][0]["value"]
    assert value["rm"] is True and value["phones"] == ["7725550001"]
    assert b.on_card(_click(value, who="ou_evil")).toast.content.startswith("只有发起人")
    b.cfg = type(b.cfg)(**{**b.cfg.__dict__, "bot_allowed_open_ids": ["ou_other"]})     # not on the bot-wide list: card click denied
    assert "没有使用" in b.on_card(_click(value)).toast.content and fake.binds == []
    b.cfg = type(b.cfg)(**{**b.cfg.__dict__, "bot_allowed_open_ids": []})
    assert "处理中" in b.on_card(_click(value)).toast.content
    b._pool.shutdown(wait=True)
    assert ids(fake, "P1") == [] and "已移除 1 人" in sent_text(lark.sent[-1])


def test_remove_command_is_denied_to_people_outside_bot_allowed_open_ids(tmp_path):
    fake = FakeMenuDms()
    b, lark = _bot(tmp_path, fake, allowed=["ou_other"])
    b._handle(PRIV, "@_user_1 减权限 7725550001 站点签入")
    assert lark.sent == [] and "没有使用" in lark.replies[-1] and fake.binds == []


def test_remove_menu_form_and_help_only_in_private(tmp_path):
    b, lark = _bot(tmp_path, FakeMenuDms(), allowed=["ou_1"])
    from app.router import MENU_FORMS, MENU_ITEMS
    assert "grant_rm" not in MENU_FORMS and "grant_rm" not in MENU_ITEMS      # one button, the dropdown picks 加 / 减
    assert [v for _t, v in MENU_FORMS["grant"][1][0][2]] == ["加权限", "减权限"]
    assert "减权限" in b._help("ou_1", True) and "减权限" not in b._help("ou_1", False)


def test_bare_undo_after_an_add_removes_exactly_the_people_it_was_added_to(tmp_path):
    fake = FakeMenuDms()
    fake.items["P2"] = [item(16790, parent=16789), item(16789)]      # already had it: must keep it
    b, lark = _bot(tmp_path, fake)
    b._handle(PRIV, "@_user_1 加权限 7725550001 7725550002 站点签入")
    value = lark.sent[-1][1]["elements"][1]["actions"][0]["value"]
    b._do_grant("oc_1", "card1", "ou_1", value)
    assert ids(fake, "P1") == [16789, 16790]
    lark.sent.clear()
    b._handle(Ctx("ou_1", "oc_1", "om_10", private=True), "@_user_1 撤回")
    assert lark.sent, lark.replies
    (kind, card), = lark.sent
    assert card["header"]["title"]["content"] == "减菜单权限" and card["elements"][1]["actions"][0]["value"]["phones"] == ["7725550001"]
    b._do_grant("oc_1", "card2", "ou_1", card["elements"][1]["actions"][0]["value"])
    assert ids(fake, "P1") == [] and ids(fake, "P2") == [16789, 16790]


def test_undo_after_add_needs_the_grant_feature_and_a_private_chat(tmp_path):
    fake = FakeMenuDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(PRIV, "@_user_1 加权限 7725550001 站点签入")
    b._do_grant("oc_1", "card1", "ou_1", lark.sent[-1][1]["elements"][1]["actions"][0]["value"])
    lark.sent.clear()
    b._handle(Ctx("ou_1", "oc_1", "om_11", private=False), "@_user_1 撤回")        # in a group: not offered
    assert lark.sent == [] and "私聊" in lark.replies[-1]


def test_zero_counts_are_not_printed(tmp_path):
    out = svc(tmp_path, FakeMenuDms())[0].execute(None, 4, 16790, False, CTX, ("7725550001",))
    assert "已新增 1 人。" in out.text and "已有" not in out.text and "本来就有" not in out.text and "失败" not in out.text


def test_undo_of_an_add_never_removes_a_sub_menu_the_person_already_had(tmp_path):
    fake = FakeMenuDms()
    fake.items["P1"] = [item(16805, parent=16791)]            # already had 一键卸车 (child of 到达)
    b, lark = _bot(tmp_path, fake)
    b._handle(PRIV, "@_user_1 加权限 7725550001 到达")
    value = lark.sent[-1][1]["elements"][1]["actions"][0]["value"]
    b._do_grant("oc_1", "card1", "ou_1", value)
    assert {16805, 16791, 16789} <= set(ids(fake, "P1"))
    lark.sent.clear()
    b._handle(Ctx("ou_1", "oc_1", "om_12", private=True), "@_user_1 撤回")
    un = lark.sent[-1][1]["elements"][1]["actions"][0]["value"]
    assert un["un"]
    b._do_grant("oc_1", "card2", "ou_1", un)
    assert ids(fake, "P1") == [16805]                          # exactly what the add created is gone, nothing else
    un2 = dict(un, un="expired")
    b._do_grant("oc_1", "card3", "ou_1", un2)
    assert "已失效" in sent_text(lark.sent[-1])


def test_confirm_card_marks_who_already_has_the_menu(tmp_path):
    fake = FakeMenuDms()
    fake.items["P1"] = [item(16790, parent=16789), item(16789)]
    b, lark = _bot(tmp_path, fake)
    b._handle(PRIV, "@_user_1 加权限 7725550001 7725550002 站点签入")
    body = lark.sent[-1][1]["elements"][0]["text"]["content"]
    assert body.count("已有该菜单，会跳过") == 1
    lark.sent.clear()
    b._handle(PRIV, "@_user_1 减权限 7725550001 7725550002 站点签入")
    body = lark.sent[-1][1]["elements"][0]["text"]["content"]
    assert "已有该菜单" in body and "没有该菜单，会跳过" in body


def test_attempt_audit_records_the_menu_list_before_the_write(tmp_path):
    fake = FakeMenuDms()
    fake.items["P1"] = [item(5000, st=2)]
    s, db = svc(tmp_path, fake)
    s.execute(None, 4, 16790, False, CTX, ("7725550001",))
    (d,) = sqlite3.connect(db).execute("select detail from audit where event='attempt'").fetchone()
    assert "before=[5000]" in d


def test_grant_refuses_when_the_list_changed_since_the_card(tmp_path):
    fake = FakeMenuDms()
    s, _ = svc(tmp_path, fake)
    out = s.execute(14, 4, 16790, False, CTX, expect=3)
    assert out.kind == INVALID and "名单在你发起之后变了" in out.text and fake.binds == []


def test_a_bare_undo_long_after_the_add_is_not_offered(tmp_path):
    fake = FakeMenuDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(PRIV, "@_user_1 加权限 7725550001 站点签入")
    b._do_grant("oc_1", "card1", "ou_1", lark.sent[-1][1]["elements"][1]["actions"][0]["value"])
    b.undo_store._conn.execute("update undo set ts='2000-01-01 00:00:00' where state='noundo'")
    lark.sent.clear()
    b._handle(Ctx("ou_1", "oc_1", "om_13", private=True), "@_user_1 撤回")
    assert lark.sent == [] and "不能撤回" in lark.replies[-1]
