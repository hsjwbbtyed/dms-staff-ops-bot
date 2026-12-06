"""Cards show the real name and the full phone number (the point of looking at them is to see who it is)."""
from app.core.outcome import Ctx
from app.features.change_phone import duplicate_card
from tests.helpers import FakeDms
from tests.test_bot import bot as reset_bot
from tests.test_fleet_add import FakeFleetDms
from tests.test_fleet_add import _bot as fleet_bot
from tests.test_menu_grant import FakeMenuDms
from tests.test_menu_grant import _bot as grant_bot
from tests.test_query import FakeQueryDms
from tests.test_query import _bot as query_bot

CTX = Ctx("ou_1", "oc_1", "om_1", private=True)


def body(lark):
    (kind, card), = [c for c in lark.sent if c[0] == "interactive"][:1]
    return "\n".join(e.get("text", {}).get("content", "") for e in card["elements"])


def test_reset_card_shows_real_name_and_full_phone(tmp_path):
    b, lark = reset_bot(tmp_path, FakeDms())                     # search returns '*** Hill' / '772***0001', detail the real ones
    b._handle(CTX, "@_user_1 重置 7725550001 me@gofo.com")
    t = body(lark)
    assert "**姓名**：A B" in t and "**手机**：7725550001" in t and "***" not in t


def test_fleet_cards_add_and_remove_show_real_name_and_full_phone(tmp_path):
    cases = (("@_user_1 添加 7725550001 LDJ-M88 driver", [{"groupId": 158, "postList": [151]}]),      # has Lead, gets Driver
             ("@_user_1 移除 7725550001 LDJ-M88 DSP Driver Lead", [{"groupId": 158, "postList": [115, 151]}]))
    for text, groups in cases:
        b, lark = fleet_bot(tmp_path, FakeFleetDms(groups=groups))
        b._handle(CTX, text)
        t = body(lark)
        assert "reset test（员工ID 496358" in t and "**手机**：7725550001" in t and "*****" not in t and "772***" not in t


def test_grant_card_lists_real_names_and_phones_in_site_mode(tmp_path):
    b, lark = grant_bot(tmp_path, FakeMenuDms())
    b._handle(CTX, "@_user_1 加权限 DFW01 站点PDA 站点签入")
    t = body(lark)
    assert "· 1001 姓名U1 7720001001 临时工" in t and "· 1002 姓名U2 7720001002" in t     # singles and the multi-site list
    assert "周***" not in t and "***" not in t


def test_grant_card_in_phone_mode_shows_full_phones_and_problem_numbers(tmp_path):
    b, lark = grant_bot(tmp_path, FakeMenuDms())
    b._handle(CTX, "@_user_1 加权限 站点PDA 站点签入 7725550001 7725550003")
    t = body(lark)
    assert "· 2001 李2001 7725550001" in t and "7725550003：已离职" in t and "***" not in t


def test_query_card_shows_real_name_and_full_phone(tmp_path):
    b, lark = query_bot(tmp_path, FakeQueryDms())
    b._handle(CTX, "@_user_1 查询 7725550002")
    t = body(lark)
    assert "李小红" in t and "手机**：7725550002" in t and "***" not in t.replace("**", "")


def test_change_phone_duplicate_card_shows_the_holders_name_and_full_phone():
    card = duplicate_card("7725550002", "7725550003", "2003", "王五")
    t = card["elements"][0]["text"]["content"]
    assert "工号 2003（王五 7725550003）" in t and "新手机号**：7725550002" in t
