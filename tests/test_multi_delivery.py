"""开通 / 关闭多人派送: command, confirm card, access (same key as 添加岗位), write, verify, 撤回."""
from types import SimpleNamespace as NS

from app.config import Config, FeatureCfg
from app.core.audit import Audit
from app.core.outcome import Ctx
from app.router import MULTI, route
from tests.helpers import FakeDms, FakeLark
from app.bot import StaffOpsBot


def bot(tmp_path, fake):
    lark = FakeLark()
    cfg = Config(fleet=FeatureCfg(True, False, ["oc_1"], []), bot_allowed_open_ids=["ou_1"])
    return StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "a.db")), lark), lark

CTX = Ctx("ou_1", "oc_1", "om_1")


def click(value, who="ou_1", chat="oc_1", card="cardM"):
    return NS(event=NS(action=NS(value=value), operator=NS(open_id=who),
                       context=NS(open_chat_id=chat, open_message_id=card)))


def test_router_reads_on_off_in_chinese_and_english_and_ignores_a_bare_mention():
    for text, to in (("开通多人派送 7725550001", "1"), ("开启多人派送 772-555-0001", "1"), ("关闭多人派送 7725550001", "0"),
                     ("取消多人派送 7725550001", "0"), ("enable multi delivery 7725550001", "1"), ("disable multi-delivery 7725550001", "0")):
        r = route(text)
        assert r.feature == MULTI and r.phone == "7725550001" and r.status == to, text
    assert route("多人派送 7725550001") is None                      # no verb: not our business
    assert route("开通多人派送 7725550001 dry").dry


def test_confirm_card_then_write_then_verified_and_undo_puts_the_switch_back(tmp_path):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 开通多人派送 7725550001")
    (_k, card), = lark.sent
    t = card["elements"][0]["text"]["content"]
    assert card["header"]["title"]["content"] == "开通多人派送" and "未开通 → 开通" in t and fake.updates == []
    confirm = card["elements"][1]["actions"][0]["value"]
    assert confirm["act"] == "multi" and "处理中" in b.on_card(click(confirm)).toast.content
    b._pool.shutdown(wait=True)
    assert len(fake.updates) == 1 and fake.updates[0]["isMultiDelivery"] == 1 and fake.updates[0]["status"] == "0"
    assert fake.detail["isMultiDelivery"] == 1
    # the snapshot lets 撤回 restore the switch (and nothing else)
    from app.features.undo import UndoService
    b.fleet.dms.list_groups = lambda: []
    b.fleet.dms.group_posts = lambda gid: []
    u = UndoService(b.fleet.dms, b.audit, b.undo_store)
    entry = b.undo_store.latest_by("ou_1")
    assert entry and entry.feature == "multi_delivery" and entry.before["multi"] == 0
    out = u.execute(entry.user_id_str, entry.id, CTX)
    assert out.kind == "done" and fake.detail["isMultiDelivery"] == 0


def test_already_in_that_state_is_a_noop_and_off_card_is_orange(tmp_path):
    fake = FakeDms()
    fake.detail["isMultiDelivery"] = 1
    b, lark = bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 开通多人派送 7725550001")
    assert lark.sent == [] and "无需修改" in lark.replies[0]
    b._handle(CTX, "@_user_1 关闭多人派送 7725550001")
    assert lark.sent[-1][1]["header"]["template"] == "orange"


def test_not_found_left_and_several_numbers(tmp_path):
    b, lark = bot(tmp_path, FakeDms(records=0))
    b._handle(CTX, "@_user_1 开通多人派送 7725550001")
    assert "不存在（外部员工）" in lark.replies[-1]
    b, lark = bot(tmp_path, FakeDms(status="1"))
    b._handle(CTX, "@_user_1 开通多人派送 7725550001")
    assert "已离职" in lark.replies[-1] and lark.sent == []
    b._handle(CTX, "@_user_1 开通多人派送 7725550001 7725550002")
    assert "一次只能改一个号码" in lark.replies[-1]


def test_same_access_as_fleet_and_only_the_requester_may_press(tmp_path):
    fake = FakeDms()
    cfg = Config(fleet=FeatureCfg(True, False, ["oc_1"], []), bot_allowed_open_ids=["ou_1"])
    lark = FakeLark()
    b = StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "m.db")), lark)
    b._handle(CTX, "@_user_1 开通多人派送 7725550001")
    confirm = lark.sent[-1][1]["elements"][1]["actions"][0]["value"]
    assert b.on_card(click(confirm, who="ou_evil")).toast.type == "error"          # not the requester
    assert b.on_card(click(confirm, chat="oc_other")).toast.type == "error"        # chat not whitelisted for 岗位
    b2 = StaffOpsBot(Config(fleet=FeatureCfg(True, False, ["oc_1"], []), bot_allowed_open_ids=["ou_ok"]), fake.client(),
                     Audit(str(tmp_path / "n.db")), FakeLark())
    assert b2.on_card(click(confirm)).toast.type == "error"                        # ou_1 is not on the bot allow-list there
    assert fake.updates == []
    b3 = StaffOpsBot(Config(bot_allowed_open_ids=["ou_1"]), fake.client(), Audit(str(tmp_path / "o.db")), FakeLark())
    b3._handle(CTX, "@_user_1 开通多人派送 7725550001")                              # fleet switched off: no card, a reason
    assert b3.lark.sent == []
