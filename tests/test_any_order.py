"""Every command takes its pieces in any order."""
import itertools

from app.bot import StaffOpsBot
from app.config import Config, FeatureCfg
from app.core.audit import Audit
from app.core.outcome import CONFIRM, Ctx
from app.router import CHANGE_PHONE, FLEET, FLEET_REMOVE, GRANT, QUERY, RESET, STATUS, help_text, route
from tests.helpers import FakeLark
from tests.test_help import bot as help_bot
from tests.test_menu_grant import FakeMenuDms, svc

CTX = Ctx("ou_1", "oc_1", "om_1")
P, Q = "7725550001", "7725550002"


def test_grant_site_system_and_menu_in_any_order(tmp_path):
    s, _ = svc(tmp_path, FakeMenuDms())
    for perm in itertools.permutations(("DFW01", "站点PDA", "站点签入")):
        out, plan = s.prepare_words(perm, CTX)
        assert out.kind == CONFIRM, perm
        assert (plan.target.group.name, plan.target.system_label, plan.target.menu_path) == ("DFW01", "站点PDA", "入库/站点签入"), perm
    out, plan = s.prepare_words(("入库/站点签入", "站点PDA", "dfw01"), CTX)               # path form, lower-case site
    assert out.kind == CONFIRM and plan.target.menu_id == 16790


def test_grant_with_phone_numbers_in_any_order(tmp_path):
    s, _ = svc(tmp_path, FakeMenuDms())
    for perm in itertools.permutations(("站点PDA", "站点签入")):
        out, plan = s.prepare_words(perm, CTX, phones=("7725550001", "7725550002"))
        assert out.kind == CONFIRM and plan.target.group is None and plan.target.menu_id == 16790, perm


def test_a_system_name_with_a_space_can_sit_anywhere():
    from app.features.menu_grant import MenuGrantService
    from tests.test_menu_grant import SYSTEMS
    class D:  # minimal stand-in: only the two lookups _order_words needs
        def list_groups(self): return []
        def menu_systems(self): return [(s["key"], s["label"]) for s in SYSTEMS]
    s = MenuGrantService(D(), None, False)
    assert s._order_words(["入库/站点签入", "Hub", "PDA"], ("1",))[1] == "Hub PDA 入库/站点签入"
    assert s._order_words(["Hub", "站点签入", "PDA"], ("1",))[1] == "Hub 站点签入 PDA"       # the two words are not adjacent: stays as written
    assert s._order_words(["站点签入", "Hub", "PDA"], ("1",))[1] == "Hub PDA 站点签入"


def test_bot_routes_grant_with_phones_in_any_order_to_the_menu_feature(tmp_path):
    fake = FakeMenuDms()
    cfg = Config(grant=FeatureCfg(True, True, ["oc_1"], ["ou_1"]))
    lark = FakeLark()
    b = StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "a.db")), lark)
    b._handle(Ctx("ou_1", "oc_1", "om_1", private=True), "@_user_1 站点签入 站点PDA 7725550001 加权限")                            # nothing in the 'usual' order
    (kind, card), = lark.sent
    assert kind == "interactive" and "按手机号或工号指定" in card["elements"][0]["text"]["content"]


def test_change_phone_numbers_in_any_order():
    for t in (f"改手机号 {P} {Q}", f"{P} {Q} 改手机号", f"{P} 改手机号 {Q}", f"改手机号 {P} 新 {Q}",
              f"改手机号 新 {Q} 旧 {P}", f"新 {Q} 改手机号 原 {P}", f"改手机号 old {P} new {Q}", f"改手机号 new {Q} old {P}"):
        r = route("@_user_1 " + t)
        assert (r.feature, r.phone, r.new_phone) == (CHANGE_PHONE, P, Q), t
    r = route(f"@_user_1 改手机号 {Q}")                       # a lone number keeps its positional meaning
    assert (r.phone, r.new_phone) == (None, Q)
    r = route(f"@_user_1 {P} 改手机号")
    assert (r.phone, r.new_phone) == (P, None)
    r = route("@_user_1 改手机号 (772) 555-0001 → +1 772 555 0002".replace("→", ""))   # formatted numbers
    assert (r.phone, r.new_phone) == (P, Q)


def test_every_other_command_already_takes_any_order():
    for t in (f"查 {P}", f"{P} 查", f"{P} 查询"):
        assert route("@_user_1 " + t).feature == QUERY, t
    for t in (f"重置 {P}", f"{P} 重置", f"{P} a@gofo.com 重置", f"a@gofo.com {P} reset"):
        r = route("@_user_1 " + t)
        assert (r.feature, r.phone) == (RESET, P), t
    for t in (f"离职 {P}", f"{P} 离职"):
        assert (route("@_user_1 " + t).feature, route("@_user_1 " + t).phone) == (STATUS, P), t
    for perm in itertools.permutations((P, "LDJ-M88", "driver")):
        r = route("@_user_1 添加 " + " ".join(perm))
        assert (r.feature, r.phone, sorted(r.words)) == (FLEET, P, ["LDJ-M88", "driver"]), perm
        r = route("@_user_1 移除 " + " ".join(perm))
        assert (r.feature, r.phone, sorted(r.words)) == (FLEET_REMOVE, P, ["LDJ-M88", "driver"]), perm
    assert route(f"@_user_1 {P} LDJ-M88 driver 添加").feature == FLEET and route("@_user_1 123456 验证码").captcha == "123456"
    assert route("@_user_1 验证码 123456").captcha == "123456"


def test_the_grant_command_is_hidden_from_help_but_still_works(tmp_path):
    b, lark = help_bot(tmp_path)
    b._handle(CTX, "@_user_1 帮助")
    assert "加权限" not in lark.replies[0] and "菜单" not in lark.replies[0]
    assert "加权限" not in help_text() and route("@_user_1 加权限 DFW01 站点PDA 站点签入").feature == GRANT


def test_english_commands_for_reset_internal_permissions_and_status():
    from app.router import route
    r = route("@_user_1 reset internal 7725550001")
    assert (r.feature, r.kind_hint) == ("reset_pwd", "internal")
    assert route("@_user_1 reset external 7725550001").kind_hint == "external"
    for t in ("add permission DFW01 站点PDA 站点签入", "grant permission DFW01 站点PDA 站点签入", "add 权限 DFW01 站点PDA 站点签入",
              "grant DFW01 站点PDA 站点签入", "give access DFW01 站点PDA 站点签入"):
        r = route("@_user_1 " + t)
        assert r.feature == "menu_grant" and r.words == ("DFW01", "站点PDA", "站点签入"), (t, r)
    assert route("@_user_1 add 7725550001 LDJ-M88 driver").feature == "fleet_add"       # roles are not permissions
    for t, st in (("resign", "1"), ("terminate", "1"), ("inactive", "1"), ("activate", "0"), ("reactivate", "0")):
        r = route(f"@_user_1 {t} 7725550001")
        assert (r.feature, r.status) == ("status", st), t
