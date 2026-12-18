from app.router import CHANGE_PHONE, CHANGE_PHONE_CONFIRM, RESET, STATUS, route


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
                 "reset pwd", "resetpwd", "ResetPWD", "改密码", "修改密码", "找回密码", "忘记密码", "重新设置",
                 "初始化密码", "change password", "forgot password"):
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


def test_change_phone_routes_basic_and_formatted():
    r = route("@_user_1 7725550001 改手机号 3015237486")
    assert (r.feature, r.phone, r.new_phone, r.dry) == (CHANGE_PHONE, "7725550001", "3015237486", False)
    r = route("@_user_1 (772)-555-0001 改手机号 (301) 523-7486 dry")
    assert (r.feature, r.phone, r.new_phone, r.dry) == (CHANGE_PHONE, "7725550001", "3015237486", True)
    assert route("@_user_1 772-555-0001改手机号301-523-7486").new_phone == "3015237486"


def test_change_phone_missing_numbers_still_routes():
    r = route("@_user_1 改手机号 3015237486")
    assert (r.feature, r.phone, r.new_phone) == (CHANGE_PHONE, None, "3015237486")
    r = route("@_user_1 7725550001 改手机号")
    assert (r.feature, r.phone, r.new_phone) == (CHANGE_PHONE, "7725550001", None)


def test_change_phone_confirm_routes_captcha():
    r = route("@_user_1 验证码 1481")
    assert (r.feature, r.captcha) == (CHANGE_PHONE_CONFIRM, "1481")
    assert route("@_user_1 captcha1481").captcha == "1481"
    assert route("@_user_1 验证码1234").captcha == "1234"


def test_change_phone_not_confused_with_reset_or_status():
    assert route("@_user_1 重置 7725550001").feature == RESET
    assert route("@_user_1 离职 7725550001").feature == STATUS


def test_mailto_link_only_visible_text_is_parsed():
    # Lark auto-links "phone email"; the hidden target must be ignored, even when it differs
    r = route("@_user_1 重置密码 [1121202600 Shijie.ho1ng@gofo.com](mailto:1121202600Shijie.hong@gofo.com)")
    assert (r.phone, r.email) == ("1121202600", "shijie.ho1ng@gofo.com")
    r = route("@_user_1 重置密码 [1121202600 a@gofo.com](mailto:1121202600a@gofo.com)")
    assert (r.phone, r.email) == ("1121202600", "a@gofo.com")
    r = route("@_user_1 reset 1121202600 [a@gofo.com](mailto:evil@evil.com)")
    assert (r.phone, r.email) == ("1121202600", "a@gofo.com")


def test_pasted_numbers_with_odd_dashes_invisible_marks_and_fullwidth_still_parse():
    """"(555) 010‑1234" showed up as a 6-digit number: the dash was a non-breaking hyphen."""
    for t in ("@_user_1 改在职 (555) 010‑1234", "@_user_1 改在职 (555) 010–1234", "@_user_1 改在职 ‎(555) 010-1234‎",
              "@_user_1 改在职 (555)‎ 010-1234", "@_user_1 改在职 (555) 010-1234", "@_user_1 改在职 （555） 010－1234",
              "@_user_1 改在职 ５５５０１０１２３４"):
        r = route(t)
        assert r and r.feature == "status" and r.phone == "5550101234", repr(t)


def test_fuzzy_status_requests_vs_questions():
    """A request phrased as a question still changes ("可以改成在职吗"); a plain question only looks ("现在是在职吗")."""
    P = "\u202a+1 (555) 010\u20111234\u202c"
    change = {"可以改成在职吗": "0", "能不能恢复在职": "0", "麻烦激活": "0", "重新启用": "0", "账号被停用了，帮忙开通": "0",
              "账号被停用了，帮忙恢复": "0", "离职了，帮忙处理一下": "1", "这个人要离职，帮忙改下": "1", "办理离职": "1",
              "改成离职吗": "1", "please reactivate": "0", "set to inactive": "1", "can you set it back to active?": "0"}
    for text, status in change.items():
        r = route(f"@_user_1 {P} {text}")
        assert r and r.feature == "status" and r.status == status and r.phone == "5550101234", text
    for text in ("现在是在职吗", "是不是离职了", "还在职吗", "查一下是不是在职", "is he still active?"):
        r = route(f"@_user_1 {P} {text}")
        assert r and r.feature == "query" and r.phone == "5550101234", text
    assert route("@_user_1 离职 7725550001").status == "1" and route("@_user_1 在职 7725550001").status == "0"


def test_a_command_word_stuck_to_a_long_number_is_split():
    """"find9296342631" must read as find + number; identifiers with a few digits (DEL01, GL700001) stay whole."""
    for word, feature in (("find", "query"), ("search", "query"), ("query", "query"), ("lookup", "query"),
                          ("reset", "reset_pwd"), ("undo", "undo"), ("active", "status")):
        text = f"@_user_1 {word}5550100123" + (" a@gofo.com" if word == "reset" else "")
        r = route(text)
        assert r and r.feature == feature and r.phone == "5550100123", text
    for text, feature in (("@_user_1 add5550100123 LDJ-M88 driver", "fleet_add"), ("@_user_1 remove5550100123 LDJ-M88 driver", "fleet_remove"),
                          ("@_user_1 5550100123find", "query")):
        r = route(text)
        assert r and r.feature == feature and r.phone == "5550100123", text
    r = route("@_user_1 find5550100123\nfind5550100124")
    assert r.targets == (("5550100123", ""), ("5550100124", ""))
    r = route("@_user_1 add 5550100123 DEL01 driver")                     # DEL01 is an organisation, not the word "del"
    assert r.feature == "fleet_add" and "DEL01" in r.words


def test_asking_who_a_number_is_means_query():
    for t, phone, job in (("@_user_1 7725550004 这个是谁", "7725550004", ""), ("@_user_1 7725550004", "7725550004", ""),
                          ("@_user_1 who is 7725550004", "7725550004", ""), ("@_user_1 (772) 555-0004 是谁的号码", "7725550004", ""),
                          ("@_user_1 这个是谁 7725550004？", "7725550004", ""), ("@_user_1 7725550004 什么情况", "7725550004", ""),
                          ("@_user_1 700001 是谁", "700001", "700001"), ("@_user_1 20250000001 是谁", "20250000001", "")):
        r = route(t)
        assert r and r.feature == "query" and r.phone == phone and r.job == job, t
    assert route("@_user_1 你好") is None and route("@_user_1 112***2600 是谁") is None
    assert route("@_user_1 7725550004 离职").feature == "status" and route("@_user_1 重置 7725550004 a@gofo.com").feature == "reset_pwd"


def test_a_bare_who_next_to_a_number_is_a_lookup_either_order():
    from app.router import QUERY
    for text, num in (("谁8132032728", "8132032728"), ("415641352谁", "415641352"), ("谁 8132032728", "8132032728"),
                      ("8132032728 谁", "8132032728"), ("谁是8132032728", "8132032728")):
        r = route(text)
        assert r and r.feature == QUERY and r.phone == num, text
    assert route("谁") is None and route("谁来处理 7725550001") is None          # no number / part of another word


def test_find_fleet_code_without_fleet_word():
    for t in ("find GRR-EAJ", "查 GRR-EAJ", "find grr-eaj"):
        r = route(t)
        assert r.feature == "query_org" and r.words[0].upper() == "GRR-EAJ", t
    assert route("find 8132032728").feature == "query"
