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
    assert kind == "interactive" and "给谁加权限" in card["elements"][0]["text"]["content"]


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


# ---------------------------------------------------------------- 口语化 / colloquial wording
def test_colloquial_wording_is_understood_for_every_feature():
    from app.router import route
    N, M = "7725550001", "7725550002"

    def feat(t):
        r = route("@_user_1 " + t.format(N=N, M=M))
        return r and (r.feature, r.status, r.remove)
    for t in ("{N} 不干了", "{N} 辞职了", "{N} 走人了", "{N} 被开了", "{N} 不在公司了", "把{N}离职"):
        assert feat(t) and feat(t)[0] == "status" and feat(t)[1] == "1", t
    for t in ("{N} 回来上班了", "{N} 重新入职", "{N} 返岗", "{N} 复工了"):
        assert feat(t) and feat(t)[0] == "status" and feat(t)[1] == "0", t
    for t in ("{N} 密码忘了", "{N} 登不上", "{N} 登录不了", "{N} can't log in", "帮{N}重置一下密码", "{N} 忘记密码了"):
        assert feat(t) and feat(t)[0] == "reset_pwd", t
    for t in ("帮我看下{N}", "{N} 是哪个站点的", "{N} 什么岗位", "{N} 有什么权限", "{N} 现在是什么状态", "看看{N}", "{N} 啥情况"):
        assert feat(t) and feat(t)[0] == "query", t
    for t in ("把{N}调到 LDJ-M88", "{N} 去 LDJ-M88 车队", "{N} 换到 LDJ-M88", "{N} 现在归 LDJ-M88 管", "{N} 挪到 LDJ-M88", "{N} 改去 LDJ-M88", "{N} to LDJ-M88"):
        assert feat(t) and feat(t)[0] == "fleet_swap", t
    for t in ("给{N}加个 LDJ-M88 的 driver", "{N} 加入 LDJ-M88 当 driver", "让{N}去 LDJ-M88 做 driver", "{N} 入 LDJ-M88 driver", "{N} 要在 LDJ-M88 做 driver",
              "安排{N}到 LDJ-M88 当 driver"):
        assert feat(t) and feat(t)[0] == "fleet_add" and not feat(t)[2], t
        assert route("@_user_1 " + t.format(N=N)).words == ("LDJ-M88", "driver"), t
    for t in ("{N} 不在 LDJ-M88 了", "把{N}从 LDJ-M88 去掉", "{N} 离开 LDJ-M88", "{N} 退出 LDJ-M88 driver", "{N} 不做 LDJ-M88 的 driver 了", "踢出 {N} LDJ-M88 driver"):
        assert feat(t) and feat(t)[0] == "fleet_remove", t
    for t in ("帮{N}开通看板权限", "{N} 要用看板", "{N} 想看看板", "把看板给{N}", "{N} 缺看板权限", "{N} 看不到看板", "{N} 打不开看板", "{N} 需要看板权限"):
        assert feat(t) and feat(t)[0] == "menu_grant" and not feat(t)[2], t
        assert route("@_user_1 " + t.format(N=N)).phones == (N,) and route("@_user_1 " + t.format(N=N)).words == ("看板",), t
    for t in ("把{N}的看板权限收了", "{N} 不要看板权限了", "取消{N}的看板", "{N} 看板权限去掉", "收回{N}看板权限"):
        assert feat(t) and feat(t)[0] == "menu_grant" and feat(t)[2] is True, t
    for t in ("{N} 换号了 新号 {M}", "{N} 号码换成 {M}", "{N} 手机号改成 {M}", "把{N}的号码改成{M}", "{N} 新号码是 {M}"):
        r = route("@_user_1 " + t.format(N=N, M=M))
        assert r and r.feature == "change_phone" and (r.phone, r.new_phone) == (N, M), t
    for t in ("{N} 开多人派送", "给{N}打开多人派送", "{N} 能多人派送吗", "{N} 要开多人派送"):
        assert feat(t) and feat(t)[0] == "multi_delivery", t
    for t in ("刚才那个改错了 撤销", "撤回上一步", "弄错了 回退一下", "撤销刚才的修改", "刚才搞错了 撤回"):
        assert feat(t) and feat(t)[0] == "undo", t
    for t in ("来个临时工", "招了个临时工 要开账号", "新来个临时工", "开个临时工账号"):
        assert feat(t) and feat(t)[0] == "create_staff", t
    for t in ("来个新司机", "新司机要开账号", "开个司机账号", "新招了个司机"):
        assert feat(t) and feat(t)[0] == "create_external", t
    for t in ("你能干嘛", "你会什么", "有啥功能", "咋用"):
        assert feat(t) and feat(t)[0] in ("menu", "help"), t


def test_colloquial_rules_do_not_hijack_ordinary_talk_or_the_exact_commands():
    from app.router import route
    for t in ("好的收到", "谢谢", "明天几点开会", "今天不干了，太累"):
        r = route("@_user_1 " + t)
        assert r is None or r.feature in ("status", "menu"), (t, r)                  # no number: never a change of data
    for t in ("添加 7725550001 LDJ-M88 driver", "移除 7725550001 LDJ-M88 driver", "离职 7725550001", "重置 7725550001", "查 7725550001"):
        r = route("@_user_1 " + t)
        assert r and r.phone == "7725550001", t


def test_colloquial_english_wording():
    from app.router import route
    N = "7725550001"

    def r(t):
        return route("@_user_1 " + t.format(N=N))
    assert r("please add {N} to LDJ-M88 as driver").feature == "fleet_add" and r("please add {N} to LDJ-M88 as driver").words == ("LDJ-M88", "driver")
    assert r("take {N} off LDJ-M88 driver").feature == "fleet_remove" and r("remove {N} from LDJ-M88 as driver").words == ("LDJ-M88", "driver")
    assert r("{N} left the company").status == "1" and r("{N} is no longer with us").status == "1" and r("{N} has quit").status == "1"
    assert r("{N} is back at work").status == "0"
    for t in ("can you check {N}", "what's the status of {N}", "who is {N}", "look at {N}"):
        assert r(t).feature == "query", t
    assert r("give {N} access to the dashboard").words == ("dashboard",)
    assert r("check fleet LDJ-M88").feature == "query_org"                      # "check" is only a query word in front of a number
