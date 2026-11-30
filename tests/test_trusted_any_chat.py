"""TRUSTED_ANY_CHAT: the people in BOT_ALLOWED_OPEN_IDS are served in any chat; nobody else is served anywhere."""
from types import SimpleNamespace as NS

from app.bot import StaffOpsBot
from app.config import Config, FeatureCfg
from app.core.audit import Audit
from app.core.security import check_access
from tests.helpers import FakeLark
from tests.test_event_gate import BOT, event
from tests.test_fleet_add import FakeFleetDms
from tests.test_query import FakeQueryDms

F = FeatureCfg(True, False, ["oc_dm"], [])                        # whitelisted: only the DM chat


def test_check_access_waiver_is_opt_in_and_only_for_the_listed():
    assert "未开通" in check_access(F, "oc_new", "ou_me", ["ou_me"], False)                   # switch off: refused
    assert check_access(F, "oc_new", "ou_me", ["ou_me"], True) is None                        # switch on: served anywhere
    assert check_access(F, "oc_new", "OU_ME", ["ou_me"], True) is None                        # case-insensitive
    assert check_access(F, "oc_new", "ou_other", ["ou_me"], True) is not None                 # not on the list: no waiver
    assert check_access(F, "oc_new", "ou_me", [], True) is not None                           # empty list (owner fallback): no waiver
    only_me = FeatureCfg(True, False, [], ["ou_me"])
    assert check_access(only_me, "oc_new", "ou_me", ["ou_me", "ou_you"], True) is None
    assert "没有使用该功能" in check_access(only_me, "oc_new", "ou_you", ["ou_me", "ou_you"], True)   # feature list still binds
    assert "尚未配置" in check_access(FeatureCfg(True, False, [], []), "oc_new", "ou_me", ["ou_me"], False)


def wait_for(cond, seconds=3.0):
    import time
    end = time.time() + seconds
    while not cond() and time.time() < end:
        time.sleep(0.01)
    assert cond()


def make(tmp_path, fake, trusted=True, allowed=("ou_me",)):
    cfg = Config(trusted_any_chat=trusted, bot_allowed_open_ids=list(allowed), owner_open_id="ou_me",
                 fleet=FeatureCfg(True, False, ["oc_dm"], ["ou_me"]), query=FeatureCfg(True, True, ["oc_dm"], ["ou_me"]))
    lark = FakeLark()
    lark.bot_open_id = lambda: BOT
    return StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "a.db")), lark), lark


def click(value, who="ou_me", chat="oc_x", card="cardG"):
    return NS(event=NS(action=NS(value=value), operator=NS(open_id=who),
                       context=NS(open_chat_id=chat, open_message_id=card)))


def test_owner_is_served_in_a_group_that_was_never_whitelisted(tmp_path):
    fake = FakeFleetDms()
    b, lark = make(tmp_path, fake)
    b.on_message(event(mentions=[BOT], sender="ou_me", text="@_user_1 添加 7725550001 LDJ-M88 driver"))
    wait_for(lambda: lark.sent or lark.replies)
    (kind, card), = lark.sent                                                               # a card, not a refusal
    assert kind == "interactive" and lark.replies == [] and fake.updates == []
    confirm = card["elements"][1]["actions"][0]["value"]
    # the click comes from that same group (oc_x)
    assert "处理中" in b.on_card(click(confirm)).toast.content
    wait_for(lambda: len(fake.updates) == 1)
    assert "已处理过" in b.on_card(click(confirm)).toast.content
    b._pool.shutdown(wait=True)
    assert len(fake.updates) == 1


def test_cancel_in_a_new_group_and_query_card_in_a_new_group(tmp_path):
    b, lark = make(tmp_path, FakeFleetDms())
    b.on_message(event(mentions=[BOT], sender="ou_me", text="@_user_1 添加 7725550001 LDJ-M88 driver"))
    wait_for(lambda: lark.sent)
    cancel = lark.sent[0][1]["elements"][1]["actions"][1]["value"]
    assert "已取消" in b.on_card(click(cancel)).toast.content
    b._pool.shutdown(wait=True)
    b, lark = make(tmp_path, FakeQueryDms())
    b.on_message(event(mentions=[BOT], sender="ou_me", text="@_user_1 查 7725550001"))
    wait_for(lambda: lark.sent or lark.replies)
    b._pool.shutdown(wait=True)
    assert lark.sent and lark.sent[0][0] == "interactive" and lark.replies == []


def test_everyone_else_is_still_ignored_everywhere_with_the_switch_on(tmp_path):
    fake = FakeFleetDms()
    b, lark = make(tmp_path, fake)
    for e in (event(mentions=[BOT], sender="ou_stranger", text="@_user_1 添加 7725550001 LDJ-M88 driver"),
              event(mentions=["ou_colleague"], sender="ou_stranger", text="@_user_2 hi"),
              event(mentions=["ou_colleague"], sender="ou_me", text="@_user_2 and I talk to a colleague"),   # owner, but not @bot
              event(chat_type="p2p", sender="ou_stranger", text="hello")):
        b.on_message(e)
    b._pool.shutdown(wait=True)
    assert lark.sent == [] and lark.replies == [] and fake.updates == []
    # a stranger cannot click the owner's card either, even in the same group
    b2, lark2 = make(tmp_path, FakeFleetDms())
    b2.on_message(event(mentions=[BOT], sender="ou_me", text="@_user_1 添加 7725550001 LDJ-M88 driver"))
    wait_for(lambda: lark2.sent)
    confirm = lark2.sent[0][1]["elements"][1]["actions"][0]["value"]
    assert "只有发起人" in b2.on_card(click(confirm, who="ou_stranger")).toast.content
    b2._pool.shutdown(wait=True)


def test_without_the_switch_a_new_group_is_still_refused_with_its_chat_id(tmp_path):
    b, lark = make(tmp_path, FakeFleetDms(), trusted=False)
    b.on_message(event(mentions=[BOT], sender="ou_me", text="@_user_1 添加 7725550001 LDJ-M88 driver"))
    b._pool.shutdown(wait=True)
    assert lark.sent == [] and len(lark.replies) == 1 and "oc_x" in lark.replies[0]
