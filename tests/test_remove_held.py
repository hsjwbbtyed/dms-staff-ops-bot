from tests.helpers import sent_text
"""Removal is matched against what the person HAS: 'manager' means the one manager he holds, no retyping."""
from types import SimpleNamespace as NS

import pytest

from app.core.outcome import CONFIRM, DONE, NOOP, NOTFOUND, INVALID, Ctx
from app.features.fleet_add import RemoveChoice
from tests.test_fleet_add import POSTS, FakeFleetDms, svc
from tests.test_fleet_add import _bot as fleet_bot

CTX = Ctx("ou_1", "oc_1", "om_1")
P = "7725550001"
MANAGERS = [(115, "Driver", "000152"), (112, "DSP Manager", "000149"), (42, "DSP Financial Manager", "000052"),
            (266, "Driver Sorter", "000315")]


@pytest.fixture(autouse=True)
def managers(monkeypatch):
    monkeypatch.setitem(POSTS, 2, MANAGERS)                      # TEST-DSP offers both manager posts and two driver posts


def click(value, who="ou_1", chat="oc_1", card="cardH"):
    return NS(event=NS(action=NS(value=value), operator=NS(open_id=who),
                       context=NS(open_chat_id=chat, open_message_id=card)))


def test_one_held_match_is_taken_without_asking_again(tmp_path):
    """The case from the screenshot: 'manager' fits two posts of the organisation, but he only has DSP Manager."""
    fake = FakeFleetDms(groups=[{"groupId": 2, "postList": [115, 112]}])
    s, _ = svc(tmp_path, fake)
    out, plan = s.prepare(P, ("manager", "TEST-DSP"), CTX, remove=True)
    assert out.kind == CONFIRM and plan.kind == "remove_post" and (plan.post_id, plan.post_name) == (112, "DSP Manager")
    assert fake.updates == []
    assert s.execute("E1", 2, 112, P, False, CTX, remove=True).kind == DONE
    assert fake.vos == [{"groupId": 2, "postList": [115]}]                          # exactly the held manager went


def test_several_held_matches_become_a_choice_not_an_error(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 2, "postList": [115, 112, 42]}])
    s, _ = svc(tmp_path, fake)
    out, plan = s.prepare(P, ("manager", "TEST-DSP"), CTX, remove=True)
    assert out.kind == CONFIRM and isinstance(plan, RemoveChoice)
    assert [n for _, n in plan.candidates] == ["DSP Manager", "DSP Financial Manager"] and fake.updates == []


def test_exact_name_wins_among_held_posts_and_non_matching_held_posts_are_ignored(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 2, "postList": [115, 266, 112]}])
    s, _ = svc(tmp_path, fake)
    out, plan = s.prepare(P, ("driver", "TEST-DSP"), CTX, remove=True)               # 'driver' is exactly one of his posts
    assert out.kind == CONFIRM and plan.post_id == 115
    out, plan = s.prepare(P, ("sorter", "TEST-DSP"), CTX, remove=True)               # part of exactly one held post
    assert plan.post_id == 266


def test_nothing_held_fits_gives_one_plain_line_and_a_typo_still_lists_the_options(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 2, "postList": [115]}])
    s, _ = svc(tmp_path, fake)
    out, plan = s.prepare(P, ("manager", "TEST-DSP"), CTX, remove=True)             # matches exist, none is his
    assert out.kind == NOOP and plan is None and "没有名字含「manager」的岗位，无需移除" in out.text and "现有岗位：Driver" in out.text
    out, _ = s.prepare(P, ("pilot", "TEST-DSP"), CTX, remove=True)                    # fits nothing in the organisation
    assert out.kind == NOTFOUND and "找不到你可分配的岗位" in out.text and "DSP Manager" in out.text
    assert fake.updates == []


def test_adding_is_unchanged_an_ambiguous_word_still_asks_for_more(tmp_path):
    s, _ = svc(tmp_path, FakeFleetDms(groups=[{"groupId": 2, "postList": [115]}]))
    out, _ = s.prepare(P, ("manager", "TEST-DSP"), CTX)
    assert out.kind == INVALID and "匹配到多个" in out.text


def test_compound_removal_also_uses_what_he_holds(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 2, "postList": [115, 112]}])
    s, _ = svc(tmp_path, fake)
    out, plan = s.prepare_multi(P, ("TEST-DSP",), (("add", ("Driver", "Sorter")), ("remove", ("manager",))), CTX)
    assert out.kind == CONFIRM and [n for _, n in plan.removes] == ["DSP Manager"] and [n for _, n in plan.adds] == ["Driver Sorter"]
    both = FakeFleetDms(groups=[{"groupId": 2, "postList": [115, 112, 42]}])
    out, _ = svc(tmp_path, both)[0].prepare_multi(P, ("TEST-DSP",), (("add", ("Driver", "Sorter")), ("remove", ("manager",))), CTX)
    assert out.kind == INVALID and "DSP Manager、DSP Financial Manager" in out.text      # a compound needs the full name


def test_bot_one_match_goes_straight_to_a_normal_confirm_card(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 2, "postList": [115, 112]}])
    b, lark = fleet_bot(tmp_path, fake)
    b._handle(CTX, f"@_user_1 移除 manager TEST-DSP {P}")
    (kind, card), = lark.sent
    actions = card["elements"][1]["actions"]
    assert kind == "interactive" and card["header"]["title"]["content"] == "移除岗位" and lark.replies == []
    assert [a["text"]["content"] for a in actions] == ["确认移除", "取消"] and actions[0]["value"]["pid"] == 112
    assert "DSP Manager" in card["elements"][0]["text"]["content"]
    assert "处理中" in b.on_card(click(actions[0]["value"])).toast.content
    b._pool.shutdown(wait=True)
    assert fake.vos == [{"groupId": 2, "postList": [115]}]


def test_bot_choice_card_removes_only_the_button_that_was_pressed(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 2, "postList": [115, 112, 42]}])
    b, lark = fleet_bot(tmp_path, fake)
    b._handle(CTX, f"@_user_1 移除 manager TEST-DSP {P}")
    (kind, card), = lark.sent
    actions = card["elements"][1]["actions"]
    labels = [a["text"]["content"] for a in actions]
    assert card["header"]["title"]["content"] == "移除岗位：请选择" and labels == ["移除 DSP Manager", "移除 DSP Financial Manager", "取消"]
    assert fake.updates == [] and all(isinstance(a["value"].get("ts"), int) for a in actions[:2])      # the candidates expire; 取消 never does
    financial = actions[1]["value"]
    assert (financial["act"], financial["pid"], financial["rm"]) == ("fleet_rm", 42, True)
    assert "处理中" in b.on_card(click(financial)).toast.content
    assert "已处理过" in b.on_card(click(actions[0]["value"])).toast.content           # the buttons share one nonce: one click only
    assert "无法取消" in b.on_card(click(actions[2]["value"])).toast.content
    b._pool.shutdown(wait=True)
    assert fake.vos == [{"groupId": 2, "postList": [115, 112]}]                          # DSP Manager is still there
    assert "已从 车队 TEST-DSP 里移除岗位「DSP Financial Manager」" in sent_text(lark.sent[-1])


def test_bot_choice_card_cancel_and_stranger(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 2, "postList": [115, 112, 42]}])
    b, lark = fleet_bot(tmp_path, fake)
    b._handle(CTX, f"@_user_1 移除 manager TEST-DSP {P}")
    actions = lark.sent[0][1]["elements"][1]["actions"]
    assert "只有发起人" in b.on_card(click(actions[0]["value"], who="ou_evil")).toast.content
    assert "已取消" in b.on_card(click(actions[2]["value"])).toast.content
    assert "已经取消" in b.on_card(click(actions[0]["value"])).toast.content
    b._pool.shutdown(wait=True)
    assert fake.updates == []
