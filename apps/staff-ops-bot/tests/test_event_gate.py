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


def run(tmp_path, data, *, allowed=(), bot_id=BOT, **cfg_extra):
    lark = FakeLark()
    lark.bot_open_id = lambda: bot_id
    b = StaffOpsBot(Config(bot_allowed_open_ids=list(allowed), owner_open_id="ou_me", **cfg_extra),
                    FakeDms().client(), Audit(str(tmp_path / "a.db")), lark)
    b.on_message(data)
    b._pool.shutdown(wait=True)
    return lark.replies + [str(c) for t, c in lark.sent if t == "interactive"]     # a non-command gets the menu card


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
    b = StaffOpsBot(Config(owner_open_id="ou_me"), FakeDms().client(), Audit(str(tmp_path / "a.db")), lark)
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


def test_nobody_but_the_allowed_person_gets_any_reply_dm_or_group(tmp_path):
    allowed = ["ou_me"]
    # a stranger: silence in a DM (used to get HELP / a refusal) and in a group, with or without @bot
    assert run(tmp_path, event(chat_type="p2p", sender="ou_stranger"), allowed=allowed) == []
    assert run(tmp_path, event(chat_type="p2p", sender="ou_stranger", text="@_user_1 重置 7725550001"), allowed=allowed) == []
    assert run(tmp_path, event(mentions=[BOT], sender="ou_stranger"), allowed=allowed) == []
    assert run(tmp_path, event(mentions=["ou_colleague"], sender="ou_stranger"), allowed=allowed) == []
    assert run(tmp_path, event(mentions=[], sender="ou_stranger"), allowed=allowed) == []
    # an app/bot sender (no open_id) is a stranger too
    assert run(tmp_path, event(mentions=[BOT], sender=""), allowed=allowed) == []
    # the allowed person: DM works, @bot in a group works, @someone-else in a group does not
    assert "用法" in run(tmp_path, event(chat_type="p2p", sender="ou_me"), allowed=allowed)[0]
    assert "用法" in run(tmp_path, event(mentions=[BOT], sender="ou_me"), allowed=allowed)[0]
    assert run(tmp_path, event(mentions=["ou_colleague"], sender="ou_me"), allowed=allowed) == []


def test_owner_in_a_group_that_is_not_whitelisted_is_told_the_chat_id(tmp_path):
    from app.config import FeatureCfg
    lark = FakeLark()
    lark.bot_open_id = lambda: BOT
    cfg = Config(bot_allowed_open_ids=["ou_me"], fleet=FeatureCfg(True, True, ["oc_other"], []))
    b = StaffOpsBot(cfg, FakeDms().client(), Audit(str(tmp_path / "a.db")), lark)
    b.on_message(event(mentions=[BOT], sender="ou_me", text="@_user_1 添加 7725550001 LDJ-M88 driver"))
    b._pool.shutdown(wait=True)
    assert len(lark.replies) == 1 and "oc_x" in lark.replies[0] and "未开通" in lark.replies[0]


def test_everything_is_closed_by_default_even_without_any_allowlist(tmp_path):
    # no BOT_ALLOWED_OPEN_IDS at all: only the owner is answered (fail-closed), DM and group alike
    assert run(tmp_path, event(chat_type="p2p", sender="ou_stranger")) == []
    assert run(tmp_path, event(mentions=[BOT], sender="ou_stranger")) == []
    assert "用法" in run(tmp_path, event(mentions=[BOT], sender="ou_me"))[0]
    assert "用法" in run(tmp_path, event(chat_type="p2p", sender="ou_me"))[0]
    assert "用法" in run(tmp_path, event(chat_type="p2p", sender="ou_ME"))[0]                  # case-insensitive
    # neither an allowlist nor an owner configured: nobody can DM, not even "ou_me"
    lark = FakeLark()
    b = StaffOpsBot(Config(), FakeDms().client(), Audit(str(tmp_path / "x.db")), lark)
    b.on_message(event(chat_type="p2p", sender="ou_me"))
    b._pool.shutdown(wait=True)
    assert lark.replies == []
    # the explicit switch brings the old behaviour back
    assert "用法" in run(tmp_path, event(chat_type="p2p", sender="ou_stranger"), open_to_all=True)[0]
    assert "用法" in run(tmp_path, event(mentions=[BOT], sender="ou_stranger"), open_to_all=True)[0]
    assert run(tmp_path, event(chat_type="p2p", sender="ou_stranger"), allowed=["ou_me"], open_to_all=True) == []


def test_an_explicit_allowlist_wins_over_the_owner(tmp_path):
    assert run(tmp_path, event(chat_type="p2p", sender="ou_me"), allowed=["ou_other"]) == []     # owner not on the list
    assert "用法" in run(tmp_path, event(chat_type="p2p", sender="ou_other"), allowed=["ou_other"])[0]


def test_other_peoples_words_are_never_logged(tmp_path, caplog):
    import logging
    caplog.set_level(logging.INFO, logger="app.bot")
    run(tmp_path, event(mentions=["ou_colleague"], sender="ou_colleague", text="@_user_2 salary is 12345 secret-words"))
    run(tmp_path, event(chat_type="p2p", sender="ou_stranger", text="stranger-dm-words"))
    run(tmp_path, event(mentions=[BOT], sender="ou_stranger", text="@_user_1 stranger-at-bot-words"))
    run(tmp_path, event(mentions=[BOT], age_s=4000, text="@_user_1 stale-words"))
    assert "secret-words" not in caplog.text and "stranger-dm-words" not in caplog.text
    assert "stranger-at-bot-words" not in caplog.text and "stale-words" not in caplog.text
    assert "<not logged>" in caplog.text and "incoming message" in caplog.text                   # metadata still logged
    caplog.clear()
    run(tmp_path, event(chat_type="p2p", sender="ou_me", text="查 1121202600"))
    assert "查 112" in caplog.text and "1121202600" not in caplog.text                          # the owner's text, phone masked


def test_a_topic_group_is_a_group_not_a_dm(tmp_path):
    # Lark chat_type is "p2p" / "group" / "topic_group": only p2p is a private chat (a non-admin never gets 加/减菜单权限 in a group)
    assert run(tmp_path, event(chat_type="topic_group", mentions=[], sender="ou_x"), allowed=["ou_x"]) == []   # not @-ing the bot: ignored
    out = run(tmp_path, event(chat_type="topic_group", mentions=[BOT], sender="ou_x", text="@_user_1 菜单"), allowed=["ou_x"])
    assert out and "菜单权限" not in out[0] and "Menu assign" not in out[0]


def test_questions_about_tasks_and_delivery_parties_are_ignored_not_answered_not_counted(tmp_path):
    from app.router import off_topic, route
    for t in ("DCU站的这个任务为什么不能修改派送方了? 请帮我把TASK202604226813改为DCU-SSG", "这个任务为什么不能改派送方", "TASK202604226813 的运单没有扫描",
              "请帮我把TASK202***6813改为DCU-SSG"):
        assert off_topic(t) and route("@_user_1 " + t) is None, t
        assert run(tmp_path, event(mentions=[BOT], sender="ou_me", text="@_user_1 " + t, mid="om_" + str(abs(hash(t))))) == []     # no menu card, no reply
    for t in ("重置密码 7725550001 a@gofo.com", "离职 7725550001", "查询 7725550001", "添加 7725550001 LDJ-M88 driver"):
        assert not off_topic(t), t
    assert run(tmp_path, event(mentions=[BOT], sender="ou_me", text="@_user_1 你好", mid="om_hello"))            # an ordinary unknown message still gets the menu
