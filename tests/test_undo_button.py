"""The 撤回这一步 button of a success card: it only OPENS the confirm card (no write), and only the requester, the
owner / allowed list and the IT group may click it."""
from app.config import Config, FeatureCfg
from app.core.audit import Audit
from app.bot import StaffOpsBot
from tests.helpers import FakeLark
from tests.test_fleet_add import CTX, FakeFleetDms, _click


def _rig(tmp_path, *, it_ids=()):
    fake = FakeFleetDms(groups=[{"groupId": 118, "postList": [259]}])
    cfg = Config(fleet=FeatureCfg(True, False, ["oc_1"], []), bot_allowed_open_ids=["ou_owner", "ou_1"],
                 owner_open_id="ou_owner", reset_it_open_ids=list(it_ids))
    lark = FakeLark()
    return fake, StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "b.db")), lark), lark


def _done_card(b, lark, fake):
    b._handle(CTX, "@_user_1 添加 7725550001, LDJ-M88, driver")
    value = lark.sent[-1][1]["elements"][1]["actions"][0]["value"]
    b.on_card(_click(value))
    b._pool.shutdown(wait=True)
    b._pool = type(b._pool)(max_workers=4)
    msg_type, card = lark.sent[-1]
    assert msg_type == "interactive" and card["header"]["template"] == "green"
    return card["elements"][1]["actions"][0]["value"]


def test_button_opens_confirm_card_without_writing(tmp_path):
    fake, b, lark = _rig(tmp_path)
    btn = _done_card(b, lark, fake)
    assert btn["act"] == "undo_open"
    writes = len(fake.updates)
    assert b.on_card(_click(btn, card="cardD")).toast.type == "info"
    b._pool.shutdown(wait=True)
    assert len(fake.updates) == writes                                    # nothing written by the click
    msg_type, card = lark.sent[-1]
    assert msg_type == "interactive" and card["header"]["title"]["content"] == "撤回上一步操作"
    confirm = card["elements"][1]["actions"][0]["value"]
    assert confirm["act"] == "undo" and confirm["requester"] == "ou_1"
    assert b.on_card(_click(confirm, who="ou_evil")).toast.content.startswith("只有发起人")


def test_stranger_cannot_open_it_but_it_group_and_owner_can(tmp_path):
    fake, b, lark = _rig(tmp_path, it_ids=("ou_it",))
    btn = _done_card(b, lark, fake)
    sent = len(lark.sent)
    assert b.on_card(_click(btn, who="ou_evil", card="c1")).toast.type == "error"
    b._pool.shutdown(wait=True)
    assert len(lark.sent) == sent                                         # stranger: nothing opened
    b._pool = type(b._pool)(max_workers=4)
    assert "只有发起人" in b.on_card(_click(btn, who="ou_evil", card="c1")).toast.content
    assert b.on_card(_click(btn, who="ou_owner", card="c2")).toast.type == "info"
    b._pool.shutdown(wait=True)
    assert len(lark.sent) == sent + 1 and lark.sent[-1][1]["elements"][1]["actions"][0]["value"]["requester"] == "ou_owner"


def test_stale_or_expired_button_is_refused(tmp_path):
    fake, b, lark = _rig(tmp_path)
    btn = _done_card(b, lark, fake)
    assert b.on_card(_click(dict(btn, ts=1), card="c3")).toast.type == "error"
    sent = len(lark.sent)
    b.on_card(_click(btn, card="c4"))
    b._pool.shutdown(wait=True)
    assert len(lark.sent) == sent + 1
    b._pool = type(b._pool)(max_workers=4)
    assert "已经弹出" in b.on_card(_click(btn, card="c4")).toast.content   # no second card from a double click


def test_done_emoji_goes_on_the_original_question_only_when_the_change_went_through(tmp_path):
    fake, b, lark = _rig(tmp_path)
    b._handle(CTX, "@_user_1 添加 7725550001, LDJ-M88, driver")
    value = lark.sent[-1][1]["elements"][1]["actions"][0]["value"]
    assert value["qid"] == CTX.message_id and lark.reactions == []        # asking is not done yet
    b.on_card(_click(value))
    b._pool.shutdown(wait=True)
    assert lark.reactions == [CTX.message_id]                              # done -> emoji on the question, not the card

    b._pool = type(b._pool)(max_workers=4)
    fake.update_works = False
    b._handle(CTX.__class__("ou_1", "oc_1", "om_2"), "@_user_1 添加 7725550001, LDJ-M88, DSP Driver Lead")
    value = lark.sent[-1][1]["elements"][1]["actions"][0]["value"]
    b.on_card(_click(value, card="cardX"))
    b._pool.shutdown(wait=True)
    assert lark.reactions == [CTX.message_id]                              # a write that did not stick: no emoji


def test_trusted_any_chat_works_with_only_the_owner_set(tmp_path):
    """Server .env had OWNER_OPEN_ID and TRUSTED_ANY_CHAT=true but no BOT_ALLOWED_OPEN_IDS: the owner's DM was refused."""
    cfg = Config(owner_open_id="ou_Owner", trusted_any_chat=True, query=FeatureCfg(True, False, [], []),
                 audit_db_path=str(tmp_path / "o.db"))
    b = StaffOpsBot(cfg, FakeFleetDms().client(), Audit(cfg.audit_db_path), FakeLark())
    assert b._access(cfg.query, "oc_dm", "ou_Owner", "query") is None
    assert b._access(cfg.query, "oc_dm", "ou_other", "query") is not None      # nobody else, DM or not
