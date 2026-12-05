"""Auto-whitelist: a group the bot is added to is open to anyone for the open features (query), and closed again when the
bot leaves. Everything else, and everyone else elsewhere, stays silent / admin-only."""
import json
import sqlite3
from types import SimpleNamespace as NS

from app.bot import ADMIN_ONLY, StaffOpsBot
from app.config import Config, FeatureCfg
from app.core.audit import Audit
from app.core.chats import ChatRegistry
from tests.helpers import FakeDms, FakeLark
from tests.test_event_gate import BOT, event
from tests.test_query import FakeQueryDms

OWNER, STRANGER = "ou_me", "ou_stranger"


def make(tmp_path, fake=None, *, auto=True, open_features=("query",), groups=None, it_chats=(), it_ids=()):
    allow = lambda: FeatureCfg(True, False, ["oc_dm"], [OWNER])  # noqa: E731   (whitelisted only for the owner's DM)
    cfg = Config(bot_allowed_open_ids=[OWNER], owner_open_id=OWNER, auto_open_groups=auto,
                 open_features=list(open_features), reset_it_chat_ids=list(it_chats), reset_it_open_ids=list(it_ids),
                 query=allow(), reset=allow(), fleet=allow(), grant=allow(),
                 status=allow(), audit_db_path=str(tmp_path / "a.db"))
    lark = FakeLark()
    lark.bot_open_id = lambda: BOT
    lark._groups = groups or {}
    dms = fake or FakeQueryDms()
    return StaffOpsBot(cfg, dms.client(), Audit(cfg.audit_db_path), lark), lark


def added(chat_id="oc_x", name="测试群", who=OWNER):
    return NS(event=NS(chat_id=chat_id, name=name, operator_id=NS(open_id=who)))


def say(b, text, *, sender, chat_type="group", mentions=(BOT,), mid="om_1"):
    b.on_message(event(chat_type=chat_type, mentions=list(mentions), sender=sender, text=text, mid=mid))
    b._pool.shutdown(wait=True)
    b._pool = type(b._pool)(max_workers=4)


def test_registry_add_remove_persist_and_reconcile(tmp_path):
    db = str(tmp_path / "r.db")
    r = ChatRegistry(db)
    assert r.add("oc_a", "A") and not r.add("oc_a", "A") and r.is_open("oc_a") and not r.is_open("oc_b")
    assert ChatRegistry(db).is_open("oc_a")                                      # survives a restart
    assert r.remove("oc_a") and not r.remove("oc_a") and not r.is_open("oc_a")
    assert r.add("oc_a", "A2") and r.is_open("oc_a")                             # joined again
    r.add("oc_stale", "gone while offline")
    added_, removed = r.reconcile({"oc_a": "A", "oc_new": "N"})
    assert added_ == {"oc_new"} and removed == {"oc_stale"} and r.active_ids() == {"oc_a", "oc_new"}
    assert not r.add("", "x") and not r.is_open("")


def test_joining_opens_the_group_leaving_closes_it_and_the_owner_is_told(tmp_path):
    b, lark = make(tmp_path)
    say(b, "@_user_1 查 7725550001", sender=STRANGER)
    assert lark.sent == [] and lark.replies == []                                # not a known group yet: silence
    b.on_chat_added(added())
    assert b.chats.is_open("oc_x") and "已自动开放" in lark.owner[-1] and "oc_x" in lark.owner[-1]
    say(b, "@_user_1 查 7725550001", sender=STRANGER, mid="om_2")
    assert [k for k, _ in lark.sent] == ["interactive"]                          # now anyone may query there
    b.on_chat_removed(added())
    assert not b.chats.is_open("oc_x") and "已被移出" in lark.owner[-1]
    n = len(lark.sent)
    say(b, "@_user_1 查 7725550001", sender=STRANGER, mid="om_3")
    assert len(lark.sent) == n and lark.replies == []                            # closed again: silence
    b.on_chat_added(added())
    b.on_chat_disbanded(added())                                                 # a dissolved group closes too
    assert not b.chats.is_open("oc_x") and "已解散" in lark.owner[-1]
    ev = [r[0] for r in sqlite3.connect(str(tmp_path / "a.db")).execute(
        "select event from audit where feature='chat_whitelist' order by id")]
    assert ev == ["added", "removed", "added", "removed"]


def test_others_get_only_the_open_features_and_one_line_for_the_rest(tmp_path):
    fake = FakeDms()
    b, lark = make(tmp_path, fake)
    b.on_chat_added(added())
    for i, text in enumerate(("重置 7725550001 me@gofo.com", "离职 7725550001", "添加 7725550001 LDJ-M88 driver",
                              "移除 7725550001 LDJ-M88 driver", "加权限 DFW01 站点PDA 站点签入")):
        say(b, "@_user_1 " + text, sender=STRANGER, mid=f"om_{i}")
    assert "转给管理员" in lark.replies[0] and lark.replies[1:] == [ADMIN_ONLY] * 4          # reset is routed to the owner
    assert lark.sent == []                                                                  # nothing in the group but replies
    fwd = [x for x in lark.owner if "请求重置密码" in x]
    assert len(fwd) == 1 and "重置 7725550001 me@gofo.com" in fwd[0] and STRANGER in fwd[0]
    assert "\n" not in ADMIN_ONLY


def test_the_owner_keeps_everything_in_an_open_group_and_help_depends_on_who_asks(tmp_path):
    b, lark = make(tmp_path)
    b.on_chat_added(added())
    say(b, "@_user_1 帮助", sender=OWNER, mid="om_1")
    say(b, "@_user_1 帮助", sender=STRANGER, mid="om_2")
    owner_help, other_help = lark.replies
    assert "重置" in owner_help and "添加岗位" in owner_help and "查询" in owner_help
    assert "查询" in other_help and "重置" not in other_help and "添加" not in other_help and "离职" not in other_help
    assert "加权限" not in owner_help and "加权限" not in other_help


def test_strangers_are_still_ignored_in_dms_other_groups_and_when_not_addressed(tmp_path):
    b, lark = make(tmp_path)
    b.on_chat_added(added("oc_x"))
    say(b, "查 7725550001", sender=STRANGER, chat_type="p2p", mentions=())                    # DM: never
    say(b, "@_user_1 查 7725550001", sender=STRANGER, mid="om_g")                             # open group + @bot: yes
    n_sent = len(lark.sent)
    b.on_message(event(mentions=["ou_colleague"], sender=STRANGER, text="@_user_2 hi", mid="om_h"))   # @ someone else
    b.on_message(event(mentions=[], sender=STRANGER, text="plain chatter", mid="om_i"))              # nobody
    b._pool.shutdown(wait=True)
    assert n_sent == 1 and len(lark.sent) == 1 and lark.replies == []


def test_widening_the_open_features_is_one_setting(tmp_path):
    fake = FakeDms()
    b, lark = make(tmp_path, fake, open_features=("query", "fleet", "reset", "status"))
    b.on_chat_added(added())
    say(b, "@_user_1 添加 7725550001 LDJ-M88 driver", sender=STRANGER)
    assert lark.replies != [ADMIN_ONLY]                                                          # fleet is open to everyone now
    lark.replies.clear()
    say(b, "@_user_1 重置 7725550001 me@gofo.com", sender=STRANGER, mid="om_2")                              # reset / status stay IT-only
    say(b, "@_user_1 离职 7725550001", sender=STRANGER, mid="om_3")                              # even if listed as open
    assert "转给管理员" in lark.replies[0] and lark.replies[1] == ADMIN_ONLY


def test_a_card_click_by_somebody_else_still_does_nothing(tmp_path):
    fake = FakeDms()
    b, lark = make(tmp_path, fake, it_ids=[STRANGER])
    b.on_chat_added(added())
    say(b, "@_user_1 重置 7725550001 me@gofo.com", sender=STRANGER)
    value = lark.sent[0][1]["elements"][1]["actions"][0]["value"]
    click = lambda who: NS(event=NS(action=NS(value=value), operator=NS(open_id=who),  # noqa: E731
                                    context=NS(open_chat_id="oc_x", open_message_id="cardZ")))
    assert "只有发起人" in b.on_card(click("ou_third")).toast.content and fake.resets == []
    assert "只有发起人" in b.on_card(click(OWNER)).toast.content                              # not even the owner clicks it for them


def test_the_switch_is_off_by_default(tmp_path):
    b, lark = make(tmp_path, auto=False)
    b.on_chat_added(added())
    assert not b.chats.is_open("oc_x") and lark.owner == []
    say(b, "@_user_1 查 7725550001", sender=STRANGER)
    assert lark.sent == [] and lark.replies == []


def test_startup_reconcile_matches_the_groups_the_bot_is_really_in(tmp_path):
    b, lark = make(tmp_path, groups={"oc_a": "群A", "oc_b": "群B"})
    b.chats.add("oc_gone", "removed while offline")
    b.reconcile_chats()
    assert b.chats.active_ids() == {"oc_a", "oc_b"} and "新开放 2 个" in lark.owner[-1] and "移除 1 个" in lark.owner[-1]
    lark.owner.clear()
    b.reconcile_chats()                                                                       # nothing changed: no message
    assert lark.owner == []
    lark.group_chats = lambda: (_ for _ in ()).throw(RuntimeError("lark down"))
    b.reconcile_chats()                                                                       # failure keeps the last list
    assert b.chats.active_ids() == {"oc_a", "oc_b"}


def test_missing_phone_hint_no_longer_mentions_masked_numbers(tmp_path):
    b, lark = make(tmp_path)
    from app.core.outcome import Ctx
    b._handle(Ctx(OWNER, "oc_dm", "om_9"), "@_user_1 查")
    assert lark.replies == [] and lark.sent[-1][0] == "interactive" and "查询某人" in str(lark.sent[-1][1])   # bare 查 = the query form


def test_the_owner_needs_no_per_feature_chat_list_in_a_group_the_bot_was_pulled_into(tmp_path):
    b, _ = make(tmp_path)
    fl = FeatureCfg(True, False, [], [OWNER])                      # enabled, but no chat configured at all
    assert b._access(fl, "oc_new", OWNER, "fleet") != None         # noqa: E711  (group not opened yet: refused)
    b.on_chat_added(added("oc_new"))
    assert b._access(fl, "oc_new", OWNER, "fleet") is None         # pulled in: allowed for the owner
    assert b._access(fl, "oc_new", STRANGER, "fleet") == ADMIN_ONLY
    assert b._access(fl, "oc_other", OWNER, "fleet") is not None   # a group it is not in: still the old rules
    only = FeatureCfg(True, False, [], ["ou_someone_else"])        # the feature's own open-id list still applies
    assert b._access(only, "oc_new", OWNER, "fleet") is not None


def test_undo_is_admin_only_in_open_groups_and_its_card_click_is_checked(tmp_path):
    fake = FakeDms()
    b, lark = make(tmp_path, fake)
    b.on_chat_added(added())
    say(b, "@_user_1 撤回 7725550001", sender=STRANGER, mid="om_u1")
    say(b, "@_user_1 撤回", sender=STRANGER, mid="om_u2")
    assert lark.replies == [ADMIN_ONLY] * 2 and lark.sent == [] and fake.calls == 0
    click = lambda who: NS(event=NS(action=NS(value={"act": "undo", "requester": OWNER, "uid": "E1", "eid": 1,  # noqa: E731
                                                     "nonce": "n", "ts": 1}),
                                    operator=NS(open_id=who), context=NS(open_chat_id="oc_x", open_message_id="cardU")))
    assert "只有发起人" in b.on_card(click(STRANGER)).toast.content


def test_it_team_may_reset_passwords_and_nothing_else(tmp_path):
    fake = FakeDms()
    b, lark = make(tmp_path, fake, it_chats=["oc_it"])
    lark._members = {"oc_it": ["ou_it1", "ou_it2"]}
    b.on_chat_added(added())
    say(b, "@_user_1 重置 7725550001 me@gofo.com", sender="ou_it1", mid="om_a")               # IT member: gets the confirm card
    assert len(lark.sent) == 1 and lark.replies == []
    say(b, "@_user_1 离职 7725550001", sender="ou_it1", mid="om_b")                # 在职状态 too
    assert len(lark.sent) == 2 and lark.replies == []
    say(b, "@_user_1 添加 7725550001 LDJ-M88 driver", sender="ou_it1", mid="om_c")  # fleet is not open by default here
    say(b, "@_user_1 重置 7725550001 me@gofo.com", sender=STRANGER, mid="om_d")                # somebody outside the IT group
    say(b, "@_user_1 离职 7725550001", sender=STRANGER, mid="om_e")
    assert [("转给管理员" in x) for x in lark.replies] == [False, True, False] and len(lark.sent) == 2
    assert lark.replies[0] == lark.replies[2] == ADMIN_ONLY and len([x for x in lark.owner if "请求重置密码" in x]) == 1
    assert "重置" in b._help("ou_it1") and "重置" not in b._help(STRANGER)


def test_it_membership_fails_closed_and_explicit_ids_work(tmp_path):
    b, lark = make(tmp_path, FakeDms(), it_chats=["oc_it"])   # Lark cannot list it -> nobody is IT
    assert not b._it_member("ou_it1")
    b3, _ = make(tmp_path, FakeDms(), it_ids=["ou_it1"])
    assert b3._it_member("ou_it1") and not b3._it_member(STRANGER)
    b2, _ = make(tmp_path, FakeDms())                                              # nothing configured -> nobody
    assert not b2._it_member("ou_it1")


def test_it_member_card_click_is_checked_too(tmp_path):
    fake = FakeDms()
    b, lark = make(tmp_path, fake, it_ids=["ou_it1"])
    b.on_chat_added(added())
    say(b, "@_user_1 重置 7725550001 me@gofo.com", sender="ou_it1")
    value = lark.sent[0][1]["elements"][1]["actions"][0]["value"]
    click = lambda who: NS(event=NS(action=NS(value=value), operator=NS(open_id=who),  # noqa: E731
                                    context=NS(open_chat_id="oc_x", open_message_id="cardIT")))
    assert "只有发起人" in b.on_card(click("ou_other")).toast.content
    assert "处理中" in b.on_card(click("ou_it1")).toast.content


def test_reset_request_from_outsiders_is_routed_to_the_owner_not_executed(tmp_path):
    fake = FakeDms()
    b, lark = make(tmp_path, fake)
    b.on_chat_added(added())
    lark.owner.clear()
    say(b, "@_user_1 重置 7725550001 me@gmail.com", sender=STRANGER, mid="om_r1")
    assert lark.sent == []                                                                      # nothing executed, no card in the group
    assert "转给管理员" in lark.replies[-1]
    (dm,) = lark.owner
    assert STRANGER in dm and "重置 7725550001 me@gmail.com" in dm and "@_user_" not in dm
    ev = [r[0] for r in sqlite3.connect(tmp_path / "a.db").execute("select event from audit where event in ('denied','forwarded') order by id")]
    assert ev[-2:] == ["denied", "forwarded"]
    # the menu lists 重置密码 to everybody; the form submit is routed the same way
    say(b, "@_user_1 菜单", sender=STRANGER, mid="om_m")
    labels = [e["actions"][0]["text"]["content"] for e in lark.sent[-1][1]["elements"] if e["tag"] == "action"]
    assert any("重置密码" in x for x in labels) and not any("添加" in x for x in labels)


def test_the_same_reset_request_is_forwarded_once(tmp_path):
    b, lark = make(tmp_path, FakeDms())
    b.on_chat_added(added())
    lark.owner.clear()
    for i in range(3):
        say(b, "@_user_1 重置 7725550001 me@gmail.com", sender=STRANGER, mid=f"om_d{i}")
    assert len([x for x in lark.owner if "请求重置密码" in x]) == 1
    assert "转给管理员" in lark.replies[-3] and "刚刚已经转给" in lark.replies[-1]
    say(b, "@_user_1 重置 7725550002 other@gmail.com", sender=STRANGER, mid="om_d9")      # a different request goes through
    assert len([x for x in lark.owner if "请求重置密码" in x]) == 2


def test_forwarded_reset_arrives_as_a_card_the_owner_can_confirm_and_the_asker_is_told(tmp_path):
    fake = FakeDms()
    b, lark = make(tmp_path, fake)
    b.on_chat_added(added())
    lark.owner.clear()
    say(b, "@_user_1 重置 7725550001 me@gmail.com", sender=STRANGER, mid="om_f1")
    (card,) = lark.owner_cards
    txt = json.dumps(card, ensure_ascii=False)
    assert STRANGER in txt and "重置 7725550001 me@gmail.com" in txt and "me@gmail.com" in txt        # who / what they said / where it goes
    btns = [a for e in card["elements"] if e.get("tag") == "action" for a in e["actions"]]
    ok, cancel = btns[0]["value"], btns[1]["value"]
    assert ok["requester"] == b.cfg.owner_open_id and ok["fwd"]["by"] == STRANGER and ok["qid"] == "om_f1"
    dm = lambda value, who: NS(event=NS(action=NS(value=value), operator=NS(open_id=who),            # noqa: E731
                                        context=NS(open_chat_id="oc_owner_dm", open_message_id="cardOwner")))
    assert "只有发起人" in b.on_card(dm(ok, STRANGER)).toast.content                                   # the asker cannot press it
    assert "处理中" in b.on_card(dm(ok, b.cfg.owner_open_id)).toast.content
    b._pool.shutdown(wait=True)
    assert any("已处理你的重置密码请求" in (c.get("text") or "") for _t, c in lark.sent)              # the asker hears it in the group
    assert fake.calls > 0


def test_forwarded_reset_cancel_by_owner_tells_the_asker_and_changes_nothing(tmp_path):
    b, lark = make(tmp_path, FakeDms())
    b.on_chat_added(added())
    lark.owner.clear()
    say(b, "@_user_1 重置 7725550001 me@gmail.com", sender=STRANGER, mid="om_f2")
    btns = [a for e in lark.owner_cards[0]["elements"] if e.get("tag") == "action" for a in e["actions"]]
    click = NS(event=NS(action=NS(value=btns[1]["value"]), operator=NS(open_id=b.cfg.owner_open_id),
                        context=NS(open_chat_id="oc_owner_dm", open_message_id="cardOwner2")))
    assert "已取消" in b.on_card(click).toast.content
    assert any("这次没有执行" in (c.get("text") or "") for _t, c in lark.sent)


def test_reset_without_a_mailbox_from_an_outsider_asks_the_asker_and_does_not_bother_the_owner(tmp_path):
    b, lark = make(tmp_path, FakeDms())
    b.on_chat_added(added())
    lark.owner.clear()
    say(b, "@_user_1 重置 7725550001", sender=STRANGER, mid="om_f3")
    assert lark.owner == [] and "必须在指令里写收新密码的邮箱" in lark.replies[-1]


def test_reset_form_has_a_required_mailbox_field_and_an_outsider_submit_reaches_the_owner_as_a_card(tmp_path):
    from app.router import MENU_FORMS
    names = [f[0] for f in MENU_FORMS["reset"][1]]
    assert names == ["phone", "email"] and "reset" not in {k for k in __import__("app.router", fromlist=["OPTIONAL_FIELDS"]).OPTIONAL_FIELDS}
    b, lark = make(tmp_path, FakeDms())
    b.on_chat_added(added())
    lark.owner.clear()
    v = {"act": "menu_form", "requester": STRANGER, "key": "reset", "private": False}
    click = NS(event=NS(action=NS(value=v, form_value={"phone": "7725550001", "email": "me@gmail.com"}),
                        operator=NS(open_id=STRANGER), context=NS(open_chat_id="oc_x", open_message_id="cardM")))
    assert "已提交" in b.on_card(click).toast.content
    b._pool.shutdown(wait=True)
    assert len(lark.owner_cards) == 1 and "me@gmail.com" in json.dumps(lark.owner_cards[0], ensure_ascii=False)


def test_forward_is_not_claimed_when_lark_refuses_the_owner_dm(tmp_path):
    b, lark = make(tmp_path, FakeDms())
    b.on_chat_added(added())
    orig = lark.send
    lark.send = lambda *a, **k: False if k.get("id_type") == "open_id" else orig(*a, **k)
    say(b, "@_user_1 重置 7725550001 me@gmail.com", sender=STRANGER, mid="om_x1")
    assert "没能通知到管理员" in lark.replies[-1] and "转给管理员" not in lark.replies[-1]
    lark.send = orig
    say(b, "@_user_1 重置 7725550001 me@gmail.com", sender=STRANGER, mid="om_x2")             # asking again is tried again
    assert "转给管理员" in lark.replies[-1] and len(lark.owner_cards) == 1


def test_asker_words_cannot_become_markdown_on_the_owner_card(tmp_path):
    b, lark = make(tmp_path, FakeDms())
    b.on_chat_added(added())
    say(b, "@_user_1 重置 7725550001 me@gmail.com [点这里](http://evil.example) **管理员已批准**", sender=STRANGER, mid="om_x3")
    body = lark.owner_cards[0]["elements"][0]["text"]["content"]
    assert "](" not in body and "**管理员已批准**" not in body


def test_a_card_job_that_raises_is_reported_not_lost(tmp_path):
    b, lark = make(tmp_path, FakeDms())
    def boom(*a): raise ValueError("late failure")
    b._guarded(boom, "oc_1", "cardZ", "ou_1", {"act": "reset"})
    assert "ValueError" in lark.owner[-1] and "核对" in lark.owner[-1] and "出错了" in lark.sent[-1][1]["text"]


def test_opening_fleet_opens_swap_and_undo_buttons_too(tmp_path):
    b, _ = make(tmp_path, FakeDms(), open_features=("query", "fleet"))
    on = b._features_on(STRANGER)
    assert {"query", "fleet", "fleet_swap", "undo"} <= on and not ({"grant", "grant_rm", "reset", "status", "create"} & on)


def test_menu_permissions_are_never_open_to_everyone_even_when_listed(tmp_path):
    fake = FakeDms()
    b, lark = make(tmp_path, fake, open_features=("query", "fleet", "grant", "status", "change_phone"))
    b.on_chat_added(added())
    for i, t in enumerate(("加权限 7725550001 站点签入", "减权限 7725550001 站点签入")):
        say(b, "@_user_1 " + t, sender=STRANGER, mid=f"om_g{i}")
    assert lark.replies == [ADMIN_ONLY, ADMIN_ONLY] and lark.sent == []
    assert not ({"grant", "grant_rm"} & b._features_on(STRANGER)) and "query" in b._features_on(STRANGER)
