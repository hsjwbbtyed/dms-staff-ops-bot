"""Confirm cards expire: the 'already clicked' memory is lost on every restart, so an old card must not work."""
import time
from types import SimpleNamespace as NS

import pytest

from tests.helpers import FakeDms
from tests.test_bot import bot as reset_bot
from tests.test_fleet_add import FakeFleetDms
from tests.test_fleet_add import _bot as fleet_bot
from tests.test_menu_grant import FakeMenuDms
from tests.test_menu_grant import _bot as grant_bot
from app.core.outcome import Ctx

CTX = Ctx("ou_1", "oc_1", "om_1", private=True)


def click(value, card="cardX"):
    return NS(event=NS(action=NS(value=value), operator=NS(open_id="ou_1"),
                       context=NS(open_chat_id="oc_1", open_message_id=card)))


def setup_reset(tmp_path):
    fake = FakeDms(); b, lark = reset_bot(tmp_path, fake)
    return b, lark, "@_user_1 重置 7725550001 me@gofo.com", lambda: fake.resets + fake.sends


def setup_grant(tmp_path):
    fake = FakeMenuDms(); b, lark = grant_bot(tmp_path, fake)
    return b, lark, "@_user_1 加权限 DFW01 站点PDA 站点签入", lambda: fake.binds


def setup_fleet(tmp_path):
    fake = FakeFleetDms(); b, lark = fleet_bot(tmp_path, fake)
    return b, lark, "@_user_1 添加 7725550001 LDJ-M88 driver", lambda: fake.updates


@pytest.mark.parametrize("setup", [setup_reset, setup_grant, setup_fleet])
def test_an_old_card_cannot_be_confirmed_but_a_fresh_one_can(tmp_path, monkeypatch, setup):
    b, lark, text, writes = setup(tmp_path)
    b._handle(CTX, text)
    value = lark.sent[0][1]["elements"][1]["actions"][0]["value"]
    assert isinstance(value["ts"], int) and abs(value["ts"] - time.time()) < 5          # stamped when issued
    real = time.time
    monkeypatch.setattr("app.bot.time.time", lambda: real() + b.cfg.card_ttl_s + 60)
    resp = b.on_card(click(value))
    assert "已过期" in resp.toast.content and writes() == []                              # expired: nothing happens
    monkeypatch.setattr("app.bot.time.time", real)
    assert "处理中" in b.on_card(click(value)).toast.content                              # still fine within the window
    b._pool.shutdown(wait=True)
    assert writes() != []


@pytest.mark.parametrize("setup", [setup_reset, setup_grant, setup_fleet])
def test_a_card_without_a_timestamp_is_treated_as_expired(tmp_path, setup):
    b, lark, text, writes = setup(tmp_path)
    b._handle(CTX, text)
    value = dict(lark.sent[0][1]["elements"][1]["actions"][0]["value"])
    value.pop("ts")                                                                      # a card issued before this rule
    assert "已过期" in b.on_card(click(value)).toast.content and writes() == []


def test_cancel_still_works_on_an_old_card(tmp_path, monkeypatch):
    b, lark, text, writes = setup_fleet(tmp_path)
    b._handle(CTX, text)
    cancel = lark.sent[0][1]["elements"][1]["actions"][1]["value"]
    real = time.time
    monkeypatch.setattr("app.bot.time.time", lambda: real() + 99999)
    assert "已取消" in b.on_card(click(cancel)).toast.content and writes() == []
