"""The 取消 button on the three confirm cards (重置密码 / 批量加菜单权限 / 添加组织岗位)."""
import sqlite3
from types import SimpleNamespace as NS

import pytest

from tests.helpers import FakeDms
from tests.test_bot import bot as reset_bot
from tests.test_fleet_add import FakeFleetDms
from tests.test_fleet_add import _bot as fleet_bot
from tests.test_menu_grant import FakeMenuDms
from tests.test_menu_grant import _bot as grant_bot


def click(value, who="ou_1", chat="oc_1", card="cardX"):
    return NS(event=NS(action=NS(value=value), operator=NS(open_id=who),
                       context=NS(open_chat_id=chat, open_message_id=card)))


def setup_reset(tmp_path):
    fake = FakeDms()
    b, lark = reset_bot(tmp_path, fake)
    return b, lark, "@_user_1 重置 7725550001 me@gofo.com", lambda: fake.resets + fake.sends


def setup_grant(tmp_path):
    fake = FakeMenuDms()
    b, lark = grant_bot(tmp_path, fake)
    return b, lark, "@_user_1 加权限 DFW01 站点PDA 站点签入", lambda: fake.binds


def setup_fleet(tmp_path):
    fake = FakeFleetDms()
    b, lark = fleet_bot(tmp_path, fake)
    return b, lark, "@_user_1 添加 7725550001 LDJ-M88 driver", lambda: fake.updates


SETUPS = [setup_reset, setup_grant, setup_fleet]


def buttons(lark):
    actions = lark.sent[0][1]["elements"][1]["actions"]
    confirm = next(a["value"] for a in actions if a["value"]["act"] != "cancel")
    cancel = next(a["value"] for a in actions if a["value"]["act"] == "cancel")
    return confirm, cancel, [a["text"]["content"] for a in actions]


@pytest.mark.parametrize("setup", SETUPS)
def test_every_confirm_card_has_confirm_then_cancel(tmp_path, setup):
    b, lark, text, _ = setup(tmp_path)
    b._handle(__ctx(), text)
    _, cancel, labels = buttons(lark)
    assert len(labels) == 2 and labels[1] == "取消" and cancel["requester"] == "ou_1"


def __ctx():
    from app.core.outcome import Ctx
    return Ctx("ou_1", "oc_1", "om_1", private=True)


@pytest.mark.parametrize("setup", SETUPS)
def test_cancel_stops_everything_and_replaces_the_card(tmp_path, setup):
    b, lark, text, writes = setup(tmp_path)
    b._handle(__ctx(), text)
    confirm, cancel, _ = buttons(lark)
    assert "只有发起人" in b.on_card(click(cancel, who="ou_evil")).toast.content          # others cannot cancel
    resp = b.on_card(click(cancel))
    assert "已取消" in resp.toast.content and resp.card.type == "raw"
    assert resp.card.data["header"]["title"]["content"] == "已取消"
    assert "elements" in resp.card.data and all(e.get("tag") != "action" for e in resp.card.data["elements"])
    assert "已经取消" in b.on_card(click(cancel)).toast.content                            # second click: harmless
    assert "已经取消" in b.on_card(click(confirm)).toast.content                           # confirm after cancel: refused
    b._pool.shutdown(wait=True)
    assert writes() == []


@pytest.mark.parametrize("setup", SETUPS)
def test_cannot_cancel_after_confirming(tmp_path, setup):
    b, lark, text, writes = setup(tmp_path)
    b._handle(__ctx(), text)
    confirm, cancel, _ = buttons(lark)
    assert "处理中" in b.on_card(click(confirm)).toast.content
    assert "无法取消" in b.on_card(click(cancel)).toast.content
    b._pool.shutdown(wait=True)
    assert writes() != []


@pytest.mark.parametrize("setup", SETUPS)
def test_cancel_goes_through_the_allowlists_and_is_audited(tmp_path, setup):
    b, lark, text, _ = setup(tmp_path)
    b._handle(__ctx(), text)
    _, cancel, _ = buttons(lark)
    b.cfg = type(b.cfg)(**{**b.cfg.__dict__, "bot_allowed_open_ids": ["ou_other"]})        # bot-wide allowlist
    assert "没有使用" in b.on_card(click(cancel)).toast.content
    b.cfg = type(b.cfg)(**{**b.cfg.__dict__, "bot_allowed_open_ids": []})
    assert "已取消" in b.on_card(click(cancel)).toast.content
    events = [r[0] for r in sqlite3.connect(str(tmp_path / ("b.db" if setup is not setup_reset else "a.db")))
              .execute("select event from audit")]
    assert "cancelled" in events
