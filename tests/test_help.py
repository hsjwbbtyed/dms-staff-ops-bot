"""Replies stay short: an unknown message gets one line, the full list only on 帮助 and only for enabled features,
and a missing/bad phone or an unknown person gets just that problem."""
from app.bot import StaffOpsBot
from app.config import Config, FeatureCfg
from app.core.audit import Audit
from app.core.outcome import Ctx
from app.router import HELP, HELP_CMD, UNKNOWN, help_text, route
from tests.helpers import FakeDms, FakeLark
from tests.test_fleet_add import FakeFleetDms
from tests.test_fleet_add import _bot as fleet_bot
from tests.test_query import FakeQueryDms
from tests.test_query import _bot as query_bot

CTX = Ctx("ou_1", "oc_1", "om_1")


def bot(tmp_path, **kw):
    allow = lambda on: FeatureCfg(on, True, ["oc_1"], [])  # noqa: E731
    cfg = Config(status=allow(kw.get("status", False)), reset=allow(kw.get("reset", True)),
                 grant=allow(kw.get("grant", True)), fleet=allow(kw.get("fleet", True)),
                 query=allow(kw.get("query", True)), change_phone=allow(kw.get("change_phone", False)),
                 owner_open_id="ou_1")
    lark = FakeLark()
    return StaffOpsBot(cfg, FakeDms().client(), Audit(str(tmp_path / "a.db")), lark), lark


def test_anything_that_is_not_a_command_gets_the_menu_card(tmp_path):
    b, lark = bot(tmp_path)
    for text in ("@_user_1 你好", "@_user_1 你怎么回事？", "@_user_1 asdf", "@_user_1 1"):
        b._handle(CTX, text)
    assert lark.replies == [] and len(lark.sent) == 4 and all(t == "interactive" for t, _ in lark.sent)
    b._handle(CTX, "@_user_1 帮助")                      # 帮助 still gives the full text
    assert lark.replies == [b._help("ou_1")] and "用法" in lark.replies[0]


def test_help_command_words_and_only_whole_message():
    for t in ("帮助", "@_user_1 帮助", "@_user_1 help", "Help", "@_user_1 ?", "@_user_1 ？", "用法", "怎么用"):
        assert route(t).feature == HELP_CMD, t
    for t in ("帮助我查 7725550001", "help me 7725550001", "@_user_1 重置 7725550001"):
        assert route(t) is None or route(t).feature != HELP_CMD, t


def test_help_lists_every_chinese_and_english_command_word_of_the_enabled_features(tmp_path):
    b, lark = bot(tmp_path)                                    # status and change_phone are off
    b._handle(CTX, "@_user_1 帮助")
    t = lark.replies[0]
    for w in ("查询", "query", "select", "search", "find", "lookup", "查车队", "check fleet", "exists",
              "添加", "add", "assign", "append", "移除", "remove", "delete", "del", "drop", "revoke", "replace", "swap",
              "撤回", "undo", "rollback", "revert", "重置", "reset", "internal", "external", "帮助", "help"):
        assert w in t, w
    assert "加权限" not in t and "grant" not in t                # hidden in groups on purpose
    assert "离职" not in t and "改手机号" not in t              # switched off: not offered
    assert "加权限" not in HELP
    assert "加权限" in help_text(None, private=True) and "grant" in help_text(None, private=True)
    assert "离职" in help_text(None) and "resign" in help_text(None) and "activate" in help_text(None)


def test_no_phone_or_bad_phone_gets_only_the_phone_problem(tmp_path):
    b, lark = bot(tmp_path)
    b._handle(CTX, "@_user_1 查")
    b._handle(Ctx("ou_1", "oc_1", "om_2"), "@_user_1 添加 LDJ-M88 driver")
    b._handle(Ctx("ou_1", "oc_1", "om_3"), "@_user_1 查 112***2600")
    b._handle(Ctx("ou_1", "oc_1", "om_4"), "@_user_1 添加 7725550001 7725550002 LDJ-M88 driver")
    for r in lark.replies:
        assert "\n" not in r and "用法" not in r and "·" not in r, r
    assert all("手机号" in r for r in lark.replies)


def test_person_or_organisation_not_found_is_one_plain_line(tmp_path):
    b, lark = fleet_bot(tmp_path, FakeFleetDms())
    b._handle(CTX, "@_user_1 添加 7725550009 LDJ-M88 driver")                      # unknown phone
    b._handle(Ctx("ou_1", "oc_1", "om_2"), "@_user_1 添加 7725550001 NOPE-XYZ driver")   # unknown organisation
    b._handle(Ctx("ou_1", "oc_1", "om_3"), "@_user_1 添加 7725550001 LDJ-M88 pilot")     # unknown post
    for r in lark.replies:
        assert "格式" not in r and "用法" not in r and "·" not in r.split("可选")[0], r
    assert "不存在" in lark.replies[0] and "没有找到组织" in lark.replies[1] and "找不到你可分配的岗位" in lark.replies[2]
    b, lark = query_bot(tmp_path, FakeQueryDms())
    b._handle(CTX, "@_user_1 查 7725550009")
    assert lark.replies == ["7725550009 不存在（外部和内部员工里都查不到），请核对手机号后重发。"]


def test_grant_line_only_in_a_private_chat_with_an_allowed_person():
    from app.router import help_text
    assert "加权限" in help_text(None, private=True) and "加权限" not in help_text(None)
    assert "加权限" not in help_text({"query"}, private=True)          # switched off -> not listed even in a DM


def test_help_and_menu_shortcuts_are_easy_to_type():
    from app.router import MENU_CMD
    for t in ("help", "/help", "/h", "h", "H", "@_user_1 /help", "@_user_1 /h", "?", "/?", "命令", "commands", "帮助", "/帮助"):
        assert route(t).feature == HELP_CMD, t
    for t in ("menu", "/menu", "/m", "m", "@_user_1 /m", "功能", "/功能", "features"):
        assert route(t).feature == MENU_CMD, t
    for t in ("help me 7725550001", "h 7725550001", "查 7725550001", "hello", "/hello", "添加 7725550001 LDJ-M88 Driver"):
        assert route(t) is None or route(t).feature not in (HELP_CMD, MENU_CMD), t


def test_query_word_may_touch_the_number():
    from app.router import QUERY, route
    for t in ("@_user_1 query779-703-4353", "@_user_1 query 779-703-4353", "@_user_1 lookup7797034353", "@_user_1 查779 703 4353"):
        r = route(t)
        assert r and r.feature == QUERY and r.phone == "7797034353", t


def test_recall_message_with_filler_words_is_not_the_dms_undo_and_jia_dao_adds():
    from app.router import FLEET, RECALL_MSG, route
    for t in ("@_user_1 撤回消息吧", "@_user_1 撤回一下消息", "@_user_1 撤销刚才的消息", "@_user_1 删除消息 3 条"):
        assert route(t).feature == RECALL_MSG, t
    r = route("@_user_1 把7725550001加到LDJ-M88 Driver")
    assert r and r.feature == FLEET and r.phone == "7725550001"
