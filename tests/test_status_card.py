"""改在职状态: confirm card, cancel, expiry, real name/phone, and the result shows who was changed."""
import sqlite3
import time
from types import SimpleNamespace as NS

from app.core.outcome import Ctx
from tests.helpers import FakeDms, sent_text
from tests.test_bot import bot

CTX = Ctx("ou_1", "oc_1", "om_1")


def click(value, who="ou_1", chat="oc_1", card="cardS"):
    return NS(event=NS(action=NS(value=value), operator=NS(open_id=who),
                       context=NS(open_chat_id=chat, open_message_id=card)))


def card_of(lark):
    return lark.sent[0][1]


def test_card_shows_real_name_phone_and_the_change_and_has_cancel(tmp_path):
    b, lark = bot(tmp_path, FakeDms())
    b._handle(CTX, "@_user_1 离职 7725550001")
    card = card_of(lark)
    t = card["elements"][0]["text"]["content"]
    assert card["header"]["title"]["content"] == "改为离职" and card["header"]["template"] == "red"
    assert "A B（员工ID 1" in t and "**手机**：7725550001" in t and "在职 → 离职" in t and "***" not in t.replace("**", "")
    actions = card["elements"][1]["actions"]
    assert [a["text"]["content"] for a in actions] == ["确认改为离职", "取消"]
    assert isinstance(actions[0]["value"]["ts"], int) and actions[1]["value"]["of"] == "status"


def test_back_to_work_card_is_green_and_noop_gets_no_card(tmp_path):
    b, lark = bot(tmp_path, FakeDms(status="1"))
    b._handle(CTX, "@_user_1 在职 7725550001")
    assert card_of(lark)["header"]["template"] == "green"
    b, lark = bot(tmp_path, FakeDms(status="1"))
    b._handle(CTX, "@_user_1 离职 7725550001")                                 # already 离职: nothing to confirm
    assert lark.sent == [] and "已经是「离职」" in lark.replies[0]


def test_confirm_writes_once_cancel_blocks_and_result_names_the_person(tmp_path):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 离职 7725550001")
    confirm = card_of(lark)["elements"][1]["actions"][0]["value"]
    cancel = card_of(lark)["elements"][1]["actions"][1]["value"]
    assert "处理中" in b.on_card(click(confirm)).toast.content
    b._pool.shutdown(wait=True)
    assert fake.detail["status"] == "1" and len(fake.updates) == 1
    text = sent_text(lark.sent[-1])
    assert "已由「在职」改为「离职」" in text and "A B" in text and "Driver" in text      # name, post, site: spot a wrong person
    assert "已处理过" in b.on_card(click(confirm)).toast.content and "无法取消" in b.on_card(click(cancel)).toast.content


def test_cancel_old_card_and_stranger(tmp_path, monkeypatch):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 离职 7725550001")
    confirm = card_of(lark)["elements"][1]["actions"][0]["value"]
    cancel = card_of(lark)["elements"][1]["actions"][1]["value"]
    assert "只有发起人" in b.on_card(click(confirm, who="ou_evil")).toast.content
    real = time.time
    monkeypatch.setattr("app.bot.time.time", lambda: real() + 99999)
    assert "已过期" in b.on_card(click(confirm)).toast.content and fake.updates == []
    assert "已取消" in b.on_card(click(cancel)).toast.content
    monkeypatch.setattr("app.bot.time.time", real)
    assert "已经取消" in b.on_card(click(confirm)).toast.content
    b._pool.shutdown(wait=True)
    assert fake.updates == [] and fake.detail["status"] == "0"


def test_dry_run_card_previews_only(tmp_path):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake, status_dry=True)
    b._handle(CTX, "@_user_1 离职 7725550001")
    t = card_of(lark)["elements"][0]["text"]["content"]
    assert "试运行" in t
    b.on_card(click(card_of(lark)["elements"][1]["actions"][0]["value"]))
    b._pool.shutdown(wait=True)
    assert fake.updates == [] and "[试运行]" in sent_text(lark.sent[-1])


def test_card_flow_audit_trail(tmp_path):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 离职 7725550001")
    b.on_card(click(card_of(lark)["elements"][1]["actions"][0]["value"]))
    b._pool.shutdown(wait=True)
    ev = [r[0] for r in sqlite3.connect(str(tmp_path / "a.db")).execute("select event from audit order by id")]
    assert ev == ["prepared", "task_backup", "attempt", "ok"]
