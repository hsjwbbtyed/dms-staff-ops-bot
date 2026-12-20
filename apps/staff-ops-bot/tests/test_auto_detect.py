"""AUTO_DETECT_*: clear commands in listed groups are handled without an @, and stay silent when they cannot be done."""
from app.bot import StaffOpsBot
from app.config import Config, FeatureCfg
from app.core.audit import Audit
from tests.helpers import FakeLark
from tests.test_event_gate import BOT, event
from tests.test_fleet_add import FakeFleetDms
from tests.test_query import FakeQueryDms


def make(tmp_path, fake, features=("swap", "query", "fleet"), chats=("oc_x",), allowed=("ou_me",)):
    lark = FakeLark()
    lark.bot_open_id = lambda: BOT
    cfg = Config(bot_allowed_open_ids=list(allowed), owner_open_id="ou_me", auto_detect_features=list(features),
                 auto_detect_chat_ids=list(chats), query=FeatureCfg(True, True, ["oc_x"], []),
                 fleet=FeatureCfg(True, True, ["oc_x"], []))
    return StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "a.db")), lark), lark


def feed(b, lark, **kw):
    b.on_message(event(**kw))
    b._pool.shutdown(wait=True)
    return lark.replies, [c for t, c in lark.sent if t == "interactive"]


def test_off_by_default_and_only_in_listed_groups_for_listed_people(tmp_path):
    for kw in (dict(features=()), dict(chats=("oc_other",)), dict(allowed=("ou_someone_else",))):
        b, lark = make(tmp_path, FakeQueryDms(), **kw)
        assert feed(b, lark, text="查 7725550001", mid="om_a") == ([], [])


def test_a_clear_query_without_at_gets_the_card_and_a_miss_is_silent(tmp_path):
    b, lark = make(tmp_path, FakeQueryDms())
    replies, cards = feed(b, lark, text="查 7725550001", mid="om_1")
    assert replies == [] and len(cards) == 1
    b, lark = make(tmp_path, FakeQueryDms())
    assert feed(b, lark, text="查 7725550009", mid="om_2") == ([], [])               # not found: nothing said, nothing to digest


def test_chatter_is_never_picked_up(tmp_path):
    b, lark = make(tmp_path, FakeQueryDms())
    for i, text in enumerate(["7725550001", "你好", "今天谁值班", "好的收到", "稍后给你回电话 7725550001 吧"]):
        replies, cards = feed(b, lark, text=text, mid=f"om_c{i}")
        assert replies == [] and cards == [], text
    assert feed(b, lark, text="查 7725550001", mentions=["ou_colleague"], mid="om_x") == ([], [])      # @ someone else


def test_only_the_enabled_features_are_picked_up(tmp_path):
    b, lark = make(tmp_path, FakeFleetDms(), features=("swap",))
    assert feed(b, lark, text="添加 7725550001 LDJ-M88 driver", mid="om_f") == ([], [])        # fleet is not enabled
    assert feed(b, lark, text="重置密码 7725550001", mid="om_r") == ([], [])
    assert feed(b, lark, text="加菜单权限 7725550001 轨迹查询", mid="om_g") == ([], [])


def test_swap_and_fleet_commands_without_at_give_a_confirm_card_only(tmp_path):
    b, lark = make(tmp_path, FakeFleetDms())
    replies, cards = feed(b, lark, text="7725550001 添加 LDJ-M88 driver", mid="om_s1")
    assert replies == [] and len(cards) <= 1                                                 # a card to confirm, never a text; nothing written
    assert not getattr(b.dms, "updates", None)


def test_an_at_to_the_bot_still_answers_normally(tmp_path):
    b, lark = make(tmp_path, FakeQueryDms())
    replies, cards = feed(b, lark, text="@_user_1 查 7725550009", mentions=[BOT], mid="om_at")
    assert replies and "不存在" in replies[0]
