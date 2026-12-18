"""One message that adds and removes posts (same person, same organisation): 添加 A 并删除 B / 把 B 换成 A / add A and remove B."""
from types import SimpleNamespace as NS

import pytest

from app.core.outcome import CONFIRM, DONE, DRY, ESCALATE, INVALID, NOOP, NOTFOUND, Ctx
from app.router import FLEET, FLEET_MULTI, FLEET_REMOVE, route
from tests.helpers import sent_text
from tests.test_fleet_add import FakeFleetDms, events, svc
from tests.test_fleet_add import _bot as fleet_bot

CTX = Ctx("ou_1", "oc_1", "om_1")
P = "7725550001"


def click(value, who="ou_1", chat="oc_1", card="cardM"):
    return NS(event=NS(action=NS(value=value), operator=NS(open_id=who),
                       context=NS(open_chat_id=chat, open_message_id=card)))


# ----------------------------------------------------------------------------- routing
def test_english_words_for_add_and_remove_and_their_siblings():
    for w in ("add", "Add", "ADD", "assign", "append"):
        r = route(f"@_user_1 {w} {P} LDJ-M88 driver")
        assert (r.feature, r.phone, sorted(r.words)) == (FLEET, P, ["LDJ-M88", "driver"]), w
    for w in ("remove", "Remove", "REMOVE", "delete", "del", "drop", "revoke"):
        r = route(f"@_user_1 {w} {P} LDJ-M88 driver")
        assert (r.feature, r.phone, sorted(r.words)) == (FLEET_REMOVE, P, ["LDJ-M88", "driver"]), w
    assert route(f"@_user_1 address {P}") is None or route(f"@_user_1 address {P}").feature != FLEET     # 'add' inside a word
    assert route("@_user_1 加权限 站点PDA 站点签入 " + P).feature == "menu_grant"                              # untouched


def test_compound_messages_are_split_into_ordered_operations():
    cases = {
        f"添加 {P} LDJ-M88 DSP Owner 并删除 DSP Manager":
            ((), (("add", ("LDJ-M88", "DSP", "Owner")), ("remove", ("DSP", "Manager")))),
        f"{P} LDJ-M88 添加 DSP Owner 移除 DSP Manager":
            (("LDJ-M88",), (("add", ("DSP", "Owner")), ("remove", ("DSP", "Manager")))),
        f"{P} LDJ-M88 add DSP Owner and remove DSP Manager":
            (("LDJ-M88",), (("add", ("DSP", "Owner")), ("remove", ("DSP", "Manager")))),
        f"删除 DSP Manager 同时新增 DSP Owner {P} LDJ-M88":
            (("LDJ-M88",)[:0], (("remove", ("DSP", "Manager")), ("add", ("DSP", "Owner", "LDJ-M88")))),
    }
    for text, (shared, ops) in cases.items():
        r = route("@_user_1 " + text)
        assert (r.feature, r.phone, r.words, r.ops) == (FLEET_MULTI, P, shared, ops), text
    assert route(f"@_user_1 添加 {P} LDJ-M88 A 并删除 B dry").dry


def test_replace_phrasings_mean_remove_old_and_add_new():
    r = route(f"@_user_1 {P} LDJ-M88 DSP Manager 换成 DSP Owner")
    assert (r.feature, r.ops[0][0], r.ops[1]) == (FLEET_MULTI, "remove", ("add", ("DSP", "Owner")))
    r = route(f"@_user_1 replace DSP Manager with DSP Owner {P} LDJ-M88")
    assert r.feature == FLEET_MULTI and r.ops == (("remove", ("DSP", "Manager")), ("add", ("DSP", "Owner", "LDJ-M88")))
    r = route(f"@_user_1 swap {P} LDJ-M88 DSP Manager with DSP Owner")
    assert r.feature == FLEET_MULTI and r.ops == (("remove", ("LDJ-M88", "DSP", "Manager")), ("add", ("DSP", "Owner")))
    r = route(f"@_user_1 把 {P} 在 LDJ-M88 的 DSP Manager 替换成 DSP Owner")
    assert r.feature == FLEET_MULTI and r.phone == P and r.ops[1] == ("add", ("DSP", "Owner"))


# ----------------------------------------------------------------------------- service
def swap_ops():
    return (("add", ("DSP", "Driver", "Lead")), ("remove", ("Driver",)))


def test_swap_the_only_post_in_one_save(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 158, "postList": [115]}])           # only 'Driver'
    s, db = svc(tmp_path, fake)
    out, plan = s.prepare_multi(P, ("LDJ-M88",), swap_ops(), CTX)
    assert out.kind == CONFIRM and fake.updates == []
    assert [n for _, n in plan.adds] == ["DSP Driver Lead"] and [n for _, n in plan.removes] == ["Driver"]
    out = s.execute_multi("E1", 158, [151], [115], P, False, CTX)
    assert out.kind == DONE and "追加岗位「DSP Driver Lead」，并移除岗位「Driver」" in out.text
    body, = fake.updates                                                         # ONE save carried both changes
    assert body["baseUserGroupsDTOList"] == [{"groupId": 158, "postList": [151]}] and fake.vos == [{"groupId": 158, "postList": [151]}]
    assert "该员工目前的组织/岗位" in out.text and events(db)[-2:] == ["attempt", "ok"]


def test_add_and_remove_with_other_posts_kept_and_group_word_anywhere(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 158, "postList": [115, 266]}, {"groupId": 118, "postList": [259]}])
    s, _ = svc(tmp_path, fake)
    for shared, ops in ((("LDJ-M88",), (("add", ("DSP", "Driver", "Lead")), ("remove", ("Driver", "Sorter")))),
                        ((), (("add", ("LDJ-M88", "DSP", "Driver", "Lead")), ("remove", ("Driver", "Sorter")))),
                        ((), (("add", ("DSP", "Driver", "Lead")), ("remove", ("Driver", "Sorter", "LDJ-M88"))))):
        out, plan = s.prepare_multi(P, shared, ops, CTX)
        assert out.kind == CONFIRM, (shared, ops)
        assert [d for d in plan.dtos if d["groupId"] == 158] == [{"groupId": 158, "postList": [115, 151]}]
        assert [d for d in plan.dtos if d["groupId"] == 118] == [{"groupId": 118, "postList": [259]}]      # others untouched


def test_parts_that_need_no_change_are_skipped_and_said_so(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 158, "postList": [115]}])
    s, _ = svc(tmp_path, fake)
    out, plan = s.prepare_multi(P, ("LDJ-M88",), (("add", ("DSP", "Driver", "Lead")), ("add", ("Driver",)),
                                                    ("remove", ("Driver", "Sorter"))), CTX)
    assert out.kind == CONFIRM and [n for _, n in plan.adds] == ["DSP Driver Lead"] and not plan.removes
    assert "已有岗位「Driver」，跳过添加" in plan.notes and "没有名字含「Driver Sorter」的岗位，跳过移除" in plan.notes
    out, plan = s.prepare_multi(P, ("LDJ-M88",), (("add", ("Driver",)), ("remove", ("DSP", "Driver", "Lead"))), CTX)
    assert out.kind == NOOP and plan is None and fake.updates == []


def test_refusals_never_touch_dms(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 158, "postList": [115]}, {"groupId": 118, "postList": [259]}])
    s, _ = svc(tmp_path, fake)
    out, _ = s.prepare_multi(P, ("LDJ-M88",), (("add", ("Driver",)), ("remove", ("Driver",))), CTX)
    assert out.kind == INVALID and "同时被添加和移除" in out.text                       # the same post both ways
    out, _ = s.prepare_multi(P, ("LDJ-M88",), (("remove", ("Driver",)), ("remove", ("Driver", "Sorter"))), CTX)
    assert out.kind == INVALID and "没有任何岗位" in out.text                          # would leave the group empty (and no add)
    out, _ = s.prepare_multi(P, ("LDJ-LGT",), (("add", ("Driver",)), ("remove", ("Driver", "Sorter"))), CTX)
    assert out.kind == INVALID and "不在 LDJ-LGT 里" in out.text                       # nothing to remove from a group he is not in
    out, _ = s.prepare_multi(P, ("LDJ-M88", "oops"), (("add", ("Driver",)), ("remove", ("DSP",))), CTX)
    assert out.kind == INVALID and "没看懂「oops」" in out.text                        # stray word before the first action
    assert fake.updates == []


def test_an_ambiguous_or_unknown_part_stops_the_whole_command(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 158, "postList": [115, 151]}])
    s, _ = svc(tmp_path, fake)
    out, _ = s.prepare_multi(P, ("LDJ-M88",), (("add", ("pilot",)), ("remove", ("Driver",))), CTX)
    assert out.kind == NOTFOUND and "pilot" in out.text
    out, _ = s.prepare_multi(P, ("NOPE-XYZ",), (("add", ("Driver",)), ("remove", ("DSP", "Driver", "Lead"))), CTX)
    assert out.kind == NOTFOUND and "组织/车队" in out.text
    out, _ = s.prepare_multi("123", ("LDJ-M88",), (("add", ("Driver",)), ("remove", ("Driver", "Sorter"))), CTX)
    assert out.kind == INVALID
    assert s.prepare_multi(P, (), (), CTX)[0].kind == INVALID
    assert fake.updates == []


def test_joining_a_second_fleet_is_not_refused_up_front_in_a_compound(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 2, "postList": [115]}])                  # already in TEST-DSP (a 车队)
    s, _ = svc(tmp_path, fake)
    out, _ = s.prepare_multi(P, ("LDJ-M88",), (("add", ("Driver",)),), CTX)
    assert out.kind == CONFIRM


def test_dry_run_unverified_save_and_assignable_posts(tmp_path):
    groups = [{"groupId": 158, "postList": [115]}]
    fake = FakeFleetDms(groups=groups)
    out = svc(tmp_path, fake, dry=True)[0].execute_multi("E1", 158, [151], [115], P, False, CTX)
    assert out.kind == DRY and fake.updates == [] and "追加岗位" in out.text and "目前的组织" not in out.text
    fake = FakeFleetDms(groups=groups, update_works=False)
    out = svc(tmp_path, fake)[0].execute_multi("E1", 158, [151], [115], P, False, CTX)
    assert out.kind == ESCALATE and "未生效" in out.text
    out = svc(tmp_path, FakeFleetDms(groups=groups))[0].execute_multi("E1", 159, [151], [], P, False, CTX)   # 151 not offered in 159
    assert out.kind == NOTFOUND


# ----------------------------------------------------------------------------- the bot: card, confirm, cancel, expiry, others
def test_bot_flow_one_card_one_save_and_cancel(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 158, "postList": [115]}, {"groupId": 118, "postList": [259]}])
    b, lark = fleet_bot(tmp_path, fake)
    b._handle(CTX, f"@_user_1 {P} LDJ-M88 添加 DSP Driver Lead 并删除 Driver")
    (kind, card), = lark.sent
    t = card["elements"][0]["text"]["content"]
    assert kind == "interactive" and fake.updates == [] and card["header"]["title"]["content"] == "修改岗位"
    assert "将追加岗位**：DSP Driver Lead" in t and "将移除岗位**：Driver" in t and "reset test" in t and "***" not in t
    actions = card["elements"][1]["actions"]
    confirm, cancel = actions[0]["value"], actions[1]["value"]
    assert [a["text"]["content"] for a in actions] == ["确认修改", "取消"] and cancel["of"] == "fleet_multi"
    assert (confirm["act"], confirm["adds"], confirm["rms"]) == ("fleet_multi", [151], [115])
    assert "已取消" in b.on_card(click(cancel)).toast.content and fake.updates == []
    assert "已经取消" in b.on_card(click(confirm)).toast.content
    b._handle(Ctx("ou_1", "oc_1", "om_2"), f"@_user_1 replace Driver with DSP Driver Lead {P} LDJ-M88")      # a fresh card
    value = lark.sent[1][1]["elements"][1]["actions"][0]["value"]
    assert "处理中" in b.on_card(click(value, card="cardM2")).toast.content
    b._pool.shutdown(wait=True)
    assert len(fake.updates) == 1 and fake.vos == [{"groupId": 158, "postList": [151]}, {"groupId": 118, "postList": [259]}]
    assert "追加岗位「DSP Driver Lead」，并移除岗位「Driver」" in sent_text(lark.sent[-1])


def test_bot_multi_card_expires_and_checks_the_clicker(tmp_path, monkeypatch):
    import time
    fake = FakeFleetDms(groups=[{"groupId": 158, "postList": [115]}])
    b, lark = fleet_bot(tmp_path, fake)
    b._handle(CTX, f"@_user_1 {P} LDJ-M88 add DSP Driver Lead and remove Driver")
    value = lark.sent[0][1]["elements"][1]["actions"][0]["value"]
    assert "只有发起人" in b.on_card(click(value, who="ou_evil")).toast.content
    real = time.time
    monkeypatch.setattr("app.bot.time.time", lambda: real() + 99999)
    assert "已过期" in b.on_card(click(value)).toast.content and fake.updates == []


@pytest.mark.parametrize("text", [f"{P} LDJ-M88 添加 DSP Driver Lead 并删除 Driver", f"replace Driver with DSP Driver Lead {P} LDJ-M88"])
def test_in_an_open_group_strangers_cannot_run_compound_post_changes(tmp_path, text):
    from app.bot import ADMIN_ONLY
    from app.config import Config, FeatureCfg
    from app.core.audit import Audit
    from tests.helpers import FakeLark
    from tests.test_event_gate import BOT, event
    fake = FakeFleetDms(groups=[{"groupId": 158, "postList": [115]}])
    cfg = Config(bot_allowed_open_ids=["ou_me"], owner_open_id="ou_me", auto_open_groups=True, open_features=["query"],
                 fleet=FeatureCfg(True, False, ["oc_dm"], ["ou_me"]), audit_db_path=str(tmp_path / "a.db"))
    lark = FakeLark()
    lark.bot_open_id = lambda: BOT
    from app.bot import StaffOpsBot
    b = StaffOpsBot(cfg, fake.client(), Audit(cfg.audit_db_path), lark)
    b.chats.add("oc_x", "open group")
    b.on_message(event(mentions=[BOT], sender="ou_stranger", text="@_user_1 " + text))
    b._pool.shutdown(wait=True)
    assert lark.replies == [ADMIN_ONLY] and lark.sent == [] and fake.updates == []
