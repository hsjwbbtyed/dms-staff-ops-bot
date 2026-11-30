from app.router import RESET, STATUS, route


def test_status_routes():
    r = route("@_user_1 离职 772-555-0001")
    assert (r.feature, r.status, r.phone, r.dry) == (STATUS, "1", "7725550001", False)
    assert route("@_user_1 在职 7725550001 dry").dry
    assert route("@_user_1 复职 7725550001 试运行").status == "0"


def test_reset_routes():
    r = route("@_user_1 重置 7725550001")
    assert (r.feature, r.phone, r.kind_hint) == (RESET, "7725550001", None)
    assert route("@_user_1 重置 内部 7725550001").kind_hint == "internal"
    assert route("@_user_1 重置外部 7725550001").kind_hint == "external"


def test_ambiguous_or_unknown_is_none():
    assert route("@_user_1 离职 在职 7725550001") is None
    assert route("@_user_1 重置 离职 7725550001") is None
    assert route("@_user_1 你好") is None


def test_missing_phone_still_routes():
    assert route("@_user_1 离职").phone is None
    assert route("@_user_1 重置 12345").phone == "12345"      # typo reaches validation


def test_reset_command_with_email_case_and_spaces():
    for text in ("@_user_1 reset 1121202600 Alice@Gofo.com",
                 "@_user_1   RESET    112-120-2600     alice@gofo.COM  ",
                 "reset　1121202600　ALICE@gofo.com",
                 "@_user_1 Reset 1121202600 alice@gofo.com dry"):
        r = route(text)
        assert (r.feature, r.phone, r.email) == (RESET, "1121202600", "alice@gofo.com"), text
    assert route("@_user_1 reset 1121202600 alice@gofo.com dry").dry


def test_email_digits_do_not_leak_into_phone_and_mention_survives():
    r = route("@_user_1 reset 1121202600 user12345678@gofo.com")
    assert r.phone == "1121202600" and r.email == "user12345678@gofo.com"
    assert route("@_user_1 reset 1121202600").email == ""          # no email -> old behaviour
    assert route("@_user_1 重置 1121202600").email == ""
    assert route("@_user_1 重置 1121202600 b@gofo.com").email == "b@gofo.com"


def test_reset_synonyms_with_email_any_order():
    for word in ("重置", "重置密码", "密码重置", "重设", "重设密码", "reset", "RESET", "Reset Password",
                 "reset pwd", "resetpwd", "ResetPWD"):
        for text in (f"@_user_1 {word} 1121202600 a@gofo.com", f"@_user_1 {word}  a@gofo.com   1121202600",
                     f"@_user_1 1121202600 a@gofo.com {word}"):
            r = route(text)
            assert r and (r.feature, r.phone, r.email) == (RESET, "1121202600", "a@gofo.com"), text


def test_synonyms_do_not_break_other_routing():
    assert route("@_user_1 重置密码 离职 1121202600") is None          # still ambiguous
    assert route("@_user_1 离职 1121202600").feature == STATUS
    assert route("@_user_1 presetting 1121202600") is None             # "reset" inside a word is not a command


def test_phone_glued_to_email_without_space():
    r = route("@_user_1 重置密码 1121202600Shijie.hong@gofo.com")
    assert (r.phone, r.email) == ("1121202600", "shijie.hong@gofo.com")
    r = route("@_user_1 reset 112-120-2600 a@gofo.com")                  # separators: phone is found normally
    assert (r.phone, r.email) == ("1121202600", "a@gofo.com")


def test_mailbox_starting_with_digits_is_not_cut_when_phone_exists():
    r = route("@_user_1 reset 1121202600 12345678abc@gofo.com")
    assert (r.phone, r.email) == ("1121202600", "12345678abc@gofo.com")


def test_mailto_link_only_visible_text_is_parsed():
    # Lark auto-links "phone email"; the hidden target must be ignored, even when it differs
    r = route("@_user_1 重置密码 [1121202600 Shijie.ho1ng@gofo.com](mailto:1121202600Shijie.hong@gofo.com)")
    assert (r.phone, r.email) == ("1121202600", "shijie.ho1ng@gofo.com")
    r = route("@_user_1 重置密码 [1121202600 a@gofo.com](mailto:1121202600a@gofo.com)")
    assert (r.phone, r.email) == ("1121202600", "a@gofo.com")
    r = route("@_user_1 reset 1121202600 [a@gofo.com](mailto:evil@evil.com)")
    assert (r.phone, r.email) == ("1121202600", "a@gofo.com")


import pytest


@pytest.mark.parametrize("text,status", [
    ("@_user_1 改在职 7725550001", "0"), ("@_user_1 改离职 7725550001", "1"),
    ("@_user_1 7725550001 改离职", "1"), ("@_user_1 7725550001改在职", "0"),      # any order, glued
    ("@_user_1 改离职7725550001", "1"), ("@_user_1 改 离 职  772 555 0001", "1"),    # spaces anywhere
    ("改　在　职　772-555-0001", "0"),                                              # full-width spaces
    ("@_user_1 帮忙把 7725550001 辞职了", "1"), ("@_user_1 7725550001 这个司机不干了", "1"),
    ("@_user_1 7725550001 开除", "1"), ("@_user_1 7725550001 停用", "1"),
    ("@_user_1 7725550001 他不在职了", "1"), ("@_user_1 7725550001 未在职", "1"),   # negation of 在职 = left
    ("@_user_1 7725550001 恢复在职", "0"), ("@_user_1 7725550001 复工", "0"),
    ("@_user_1 重新入职 7725550001", "0"), ("@_user_1 7725550001 激活", "0"),
    ("@_user_1 7725550001 没离职", "0"), ("@_user_1 7725550001 未离职", "0"),       # negation of 离职 = active
    ("@_user_1 deactivate 7725550001", "1"), ("@_user_1 7725550001 Terminate", "1"),
    ("@_user_1 reactivate 7725550001", "0"), ("@_user_1 7725550001 REHIRE", "0"),
])
def test_status_synonyms_order_and_spacing(text, status):
    r = route(text)
    assert r is not None and (r.feature, r.status, r.phone) == (STATUS, status, "7725550001"), text


@pytest.mark.parametrize("text", [
    "@_user_1 离职 在职 7725550001",             # contradictory
    "@_user_1 恢复密码 7725550001",              # password talk is not a status change
    "@_user_1 7725550001 忘记 password 激活",
    "@_user_1 帮我看看 7725550001",              # no intent
])
def test_status_ambiguous_returns_none(text):
    assert route(text) is None, text


def test_phone_is_not_confused_with_dates_or_counts():
    r = route("@_user_1 2026-11-30 改离职 7725550001")
    assert r.phone == "7725550001"
    assert route("@_user_1 改离职 3 个 7725550001").phone == "7725550001"
    assert route("@_user_1 改离职 77255500").phone == "77255500"        # typo still reaches validation


def test_reset_still_wins_over_status_words():
    assert route("@_user_1 重置 7725550001").feature == RESET
    assert route("@_user_1 reset 7725550001").feature == RESET


@pytest.mark.parametrize("phone_text", [
    "(772)-555-0001", "(772) 555-0001", "(772)555-0001", "772-555-0001", "772.555.0001", "772 555 0001",
    "772/555/0001", "7725550001", "+1 (772) 555-0001", "+1-772-555-0001", "1-772-555-0001", "1 772 555 0001",
    "17725550001", "772–555–0001", "772—555—0001", "772 — 555 — 0001", "772‑555‑0001",      # en/em/nb dashes
    "（772）555-0001", "（７７２）５５５－０００１", "７７２５５５０００１",                  # full-width
    "( 772 ) - 555 - 0001",
])
def test_phone_formats(phone_text):
    for text in (f"@_user_1 改离职 {phone_text}", f"@_user_1 {phone_text} 改离职", f"@_user_1 改离职{phone_text}"):
        r = route(text)
        assert r is not None and r.feature == STATUS and r.status == "1", text
        assert r.phone in ("7725550001", "17725550001"), (text, r.phone)
        assert not r.multi, text


def test_phone_not_cut_out_of_longer_digit_runs():
    assert route("@_user_1 改离职 772555000123").phone == "772555000123"       # 12 digits -> validation error
    assert route("@_user_1 改离职 772555001").phone == "772555001"             # 9 digits  -> validation error


def test_multiple_phones_are_flagged_not_silently_truncated():
    assert route("@_user_1 改离职 7725550001 7725550002").multi
    assert route("@_user_1 改离职 (772)555-0001, (857) 555-0002").multi
    assert route("@_user_1 改离职 7725550001 7725550001").multi is False       # same number twice = one


def test_reset_with_formatted_phone_and_email():
    r = route("@_user_1 reset (112) 120-2600 alice@gofo.com")
    assert (r.feature, r.phone, r.email) == (RESET, "1121202600", "alice@gofo.com")
