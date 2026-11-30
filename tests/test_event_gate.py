"""The gate in front of everything: which Lark events the bot may even look at (and answer)."""
import json
import time
from types import SimpleNamespace as NS

from app.bot import StaffOpsBot
from app.config import Config
from app.core.audit import Audit
from tests.helpers import FakeDms, FakeLark

BOT = "ou_bot"


def event(*, chat_type="group", mentions=(), sender="ou_me", age_s=1, text="@_user_1 你好", mid="om_1"):
    msg = NS(message_id=mid, message_type="text", chat_type=chat_type, chat_id="oc_x",
             content=json.dumps({"text": text}), create_time=str(int((time.time() - age_s) * 1000)),
             mentions=[NS(id=NS(open_id=o)) for o in mentions])
    return NS(event=NS(message=msg, sender=NS(sender_id=NS(open_id=sender))))


def run(tmp_path, data, *, allowed=(), bot_id=BOT):
    lark = FakeLark()
    lark.bot_open_id = lambda: bot_id
    b = StaffOpsBot(Config(bot_allowed_open_ids=list(allowed)), FakeDms().client(),
                    Audit(str(tmp_path / "a.db")), lark)
    b.on_message(data)
    b._pool.shutdown(wait=True)
    return lark.replies


def test_group_message_mentioning_someone_else_is_ignored(tmp_path):
    assert run(tmp_path, event(mentions=["ou_colleague"])) == []          # the bug: it used to answer with HELP
    assert run(tmp_path, event(mentions=[])) == []


def test_group_message_mentioning_the_bot_is_handled(tmp_path):
    assert "用法" in run(tmp_path, event(mentions=[BOT]))[0]
    assert "用法" in run(tmp_path, event(mentions=["ou_colleague", BOT]))[0]


def test_stale_backlog_is_never_executed_groups_silent_dms_told(tmp_path):
    assert run(tmp_path, event(mentions=[BOT], age_s=3920)) == []         # redelivered after a reconnect: silence in groups
    out = run(tmp_path, event(chat_type="p2p", age_s=316, text="@_user_1 离职 7725550001"))
    assert len(out) == 1 and "没有执行" in out[0] and "5 分钟前" in out[0]   # a DM gets one explicit notice, nothing runs
    assert "用法" in run(tmp_path, event(chat_type="p2p", age_s=30))[0]    # fresh DM still works


def test_stale_dm_notice_only_for_allowed_senders_and_only_once(tmp_path):
    assert run(tmp_path, event(chat_type="p2p", age_s=400, sender="ou_stranger"), allowed=["ou_me"]) == []
    lark = FakeLark()
    b = StaffOpsBot(Config(), FakeDms().client(), Audit(str(tmp_path / "a.db")), lark)
    d = event(chat_type="p2p", age_s=400, mid="om_same")
    b.on_message(d)
    b.on_message(d)                                                      # Lark redelivers the same event
    b._pool.shutdown(wait=True)
    assert len(lark.replies) == 1


def test_dm_is_always_ours(tmp_path):
    assert "用法" in run(tmp_path, event(chat_type="p2p"))[0]


def test_group_sender_outside_bot_wide_allowlist_gets_silence(tmp_path):
    assert run(tmp_path, event(mentions=[BOT], sender="ou_stranger"), allowed=["ou_me"]) == []
    assert "用法" in run(tmp_path, event(mentions=[BOT], sender="ou_ME"), allowed=["ou_me"])[0]   # case-insensitive


def test_unknown_bot_id_fails_closed_in_groups_only(tmp_path):
    assert run(tmp_path, event(mentions=[BOT]), bot_id=None) == []
    assert "用法" in run(tmp_path, event(chat_type="p2p"), bot_id=None)[0]
