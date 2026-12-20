import json
from types import SimpleNamespace as NS

from app.bot import StaffOpsBot
from app.config import Config, FeatureCfg
from app.core.audit import Audit
from app.core.outcome import Ctx
from tests.helpers import FakeDms, FakeLark, sent_text

CTX = Ctx("ou_1", "oc_1", "om_1")


def bot(tmp_path, fake, *, status_dry=False, reset_dry=False, change_phone_dry=False):
    cfg = Config(status=FeatureCfg(True, status_dry, ["oc_1"], []),
                 reset=FeatureCfg(True, reset_dry, ["oc_1"], []),
                 change_phone=FeatureCfg(True, change_phone_dry, ["oc_1"], []), reset_email_domains=["gofo.com"])
    lark = FakeLark()
    b = StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "a.db")), lark)
    b.reset.dms.find_internal_email_by_employee_no = lambda no: "me@gofo.com"
    return b, lark


def test_status_sends_a_card_first_and_writes_only_after_confirm(tmp_path):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 离职 7725550001")
    (kind, card), = lark.sent
    assert kind == "interactive" and fake.updates == [] and lark.replies == []           # nothing written yet
    value = card["elements"][1]["actions"][0]["value"]
    assert (value["act"], value["to"]) == ("status", "1")
    b._do_status("oc_1", "card1", "ou_1", value)
    assert fake.detail["status"] == "1" and "已由「在职」改为「离职」" in sent_text(lark.sent[-1]) and lark.owner == []


def test_not_found_replies_without_bothering_owner(tmp_path):
    b, lark = bot(tmp_path, FakeDms(records=0))
    b._handle(CTX, "@_user_1 离职 7725550001")
    assert lark.replies == ["7725550001 不存在，请核对手机号后重发。"] and lark.owner == [] and lark.reactions == []


def test_anomaly_dms_owner(tmp_path):
    b, lark = bot(tmp_path, FakeDms(update_works=False))
    b._handle(CTX, "@_user_1 离职 7725550001")
    b.on_card(NS(event=NS(action=NS(value=lark.sent[0][1]["elements"][1]["actions"][0]["value"]), operator=NS(open_id="ou_1"),
                          context=NS(open_chat_id="oc_1", open_message_id="cardS"))))
    b._pool.shutdown(wait=True)
    assert len(lark.owner) == 1 and "需人工处理" in lark.owner[0]


def test_feature_whitelist_is_separate(tmp_path):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake)
    b.cfg.reset.allowed_chat_ids.clear()
    b.cfg.reset.allowed_chat_ids.append("oc_other")
    b._handle(CTX, "@_user_1 重置 7725550001 me@gofo.com")
    assert "未开通" in lark.replies[0] and fake.resets == []
    b._handle(Ctx("ou_1", "oc_1", "om_2"), "@_user_1 离职 7725550001")      # status still allowed: gets its card
    assert [k for k, _ in lark.sent] == ["interactive"] and fake.updates == []


def test_reset_flow_card_then_confirm(tmp_path):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 重置 7725550001 me@gofo.com")
    (msg_type, card), = lark.sent
    assert msg_type == "interactive" and fake.resets == []           # nothing happens before the click
    value = card["elements"][1]["actions"][0]["value"]
    b._do_reset("oc_1", "card1", "ou_1", value)
    assert fake.sends == [{"email": "me@gofo.com", "userId": "E0"}]
    assert "已发送到 me@gofo.com" in sent_text(lark.sent[-1])


def test_help_and_missing_phone(tmp_path):
    b, lark = bot(tmp_path, FakeDms())
    b._handle(CTX, "@_user_1 你好")
    b._handle(CTX, "@_user_1 离职")
    assert lark.sent[0][0] == "interactive" and "功能菜单" in str(lark.sent[0][1])     # not a command -> the menu card
    assert lark.sent[1][0] == "interactive" and "离职 / 复职" in str(lark.sent[1][1]) and lark.replies == []   # a bare command opens its form


def _card_value(lark):
    card = [c for c in lark.sent if c[0] == "interactive"][0][1]
    return card, card["elements"][1]["actions"][0]["value"]


def test_reset_with_email_in_command_end_to_end(tmp_path):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake)
    b._handle(CTX, "@_user_1  RESET  7725550001   Boss@Gofo.com")
    card, value = _card_value(lark)
    assert value["email"] == "boss@gofo.com" and "boss@gofo.com" in json.dumps(card, ensure_ascii=False)
    b._do_reset("oc_1", "om_card", "ou_1", value)
    assert fake.sends == [{"email": "boss@gofo.com", "userId": "E0"}]


def test_reset_with_foreign_domain_is_refused_before_any_card(tmp_path):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 reset 7725550001 me@evil.com")
    assert not [c for c in lark.sent if c[0] == "interactive"]
    assert "域名不在允许范围" in lark.replies[0] and fake.resets == []


def test_dry_keyword_on_reset_previews_and_never_writes_even_with_dry_run_off(tmp_path):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake, reset_dry=False)          # RESET_DRY_RUN=false: would really reset
    b._handle(CTX, "@_user_1 重置 7725550001 试运行 a@gofo.com")
    card, value = _card_value(lark)
    assert value["dry"] is True and "试运行" in json.dumps(card, ensure_ascii=False)
    b._do_reset("oc_1", "om_card", "ou_1", value)
    assert fake.resets == [] and fake.sends == []
    assert "试运行" in sent_text(lark.sent[-1])


def test_reset_without_dry_keyword_still_really_resets_when_dry_run_off(tmp_path):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake, reset_dry=False)
    b._handle(CTX, "@_user_1 reset 7725550001 a@gofo.com")
    _, value = _card_value(lark)
    assert value["dry"] is False
    b._do_reset("oc_1", "om_card", "ou_1", value)
    assert fake.sends == [{"email": "a@gofo.com", "userId": "E0"}]


def _card_click(value, who="ou_1", chat="oc_1", card="cardP"):
    return NS(event=NS(action=NS(value=value), operator=NS(open_id=who), context=NS(open_chat_id=chat, open_message_id=card)))


def test_change_phone_end_to_end_confirm_card_then_code(tmp_path):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 7725550001 改手机号 3015237486")
    assert fake.sms_captchas == [] and not lark.replies                 # nothing is texted until the requester confirms
    (_t, card), = lark.sent
    assert card["header"]["title"]["content"] == "改手机号：发送验证码" and "3015237486" in str(card)
    value = card["elements"][1]["actions"][0]["value"]
    assert value["act"] == "change_phone" and card["elements"][1]["actions"][1]["value"]["act"] == "cancel"
    assert b.on_card(_card_click(value, who="ou_evil")).toast.content.startswith("只有发起人")
    assert "处理中" in b.on_card(_card_click(value)).toast.content
    b._pool.shutdown(wait=True)
    assert fake.sms_captchas == [{"appid": "web", "areaCode": "+1", "phone": "3015237486"}]
    assert "验证码已发送" in sent_text(lark.sent[-1])
    assert "已处理过" in b.on_card(_card_click(value)).toast.content       # a second click does not text the number again
    assert len(fake.sms_captchas) == 1
    b._handle(Ctx("ou_1", "oc_1", "om_2"), "@_user_1 验证码 1481")
    assert "7725550001" in lark.replies[-1] and "3015237486" in lark.replies[-1]
    assert fake.phone_updates and fake.phone_updates[0]["phoneCaptcha"] == "1481"


def test_change_phone_cancel_texts_nobody(tmp_path):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 7725550001 改手机号 3015237486")
    cancel = lark.sent[0][1]["elements"][1]["actions"][1]["value"]
    assert b.on_card(_card_click(cancel)).toast.content.startswith("已取消")
    confirm = lark.sent[0][1]["elements"][1]["actions"][0]["value"]
    assert "已经取消" in b.on_card(_card_click(confirm)).toast.content
    assert fake.sms_captchas == []


def test_change_phone_a_number_held_by_an_internal_employee_is_refused_before_any_sms(tmp_path):
    fake = FakeDms(internal=[{"jobNumber": "700001", "userIdStr": "I1", "status": "0", "email": "a@gofo.com", "phone": "3015237486"}])
    b, lark = bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 7725550001 改手机号 3015237486")
    assert fake.sms_captchas == []
    (_t, card), = lark.sent
    assert card["header"]["title"]["content"] == "改手机号 - 无法修改" and "工号 700001" in str(card)


def test_change_phone_duplicate_number_sends_card_not_sms(tmp_path):
    fake = FakeDms(extra_external=[{"userIdStr": "E9", "userNo": "9", "phone": "3015237486", "status": "0"}])
    b, lark = bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 7725550001 改手机号 3015237486")
    assert fake.sms_captchas == []
    (msg_type, card), = lark.sent
    assert msg_type == "interactive" and card["header"]["title"]["content"] == "改手机号 - 无法修改"
    assert lark.replies == []


def test_change_phone_with_a_single_number_is_an_error_asking_for_two(tmp_path):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake)
    for i, text in enumerate(("7725550001 改手机号", "改手机号 7725550001", "改手机号 7725550001 7725550001",
                              "改手机号 772***0001 3015237486", "改手机号")):
        b._handle(Ctx("ou_1", "oc_1", f"om_{i}"), "@_user_1 " + text)
    assert len(lark.replies) == 5 and lark.sent == [] and fake.calls == 0                    # DMS is never touched
    for r in lark.replies:
        assert "旧号和新号两个不同的手机号" in r and "\n" not in r


def test_change_phone_confirm_without_pending(tmp_path):
    b, lark = bot(tmp_path, FakeDms())
    b._handle(CTX, "@_user_1 验证码 1481")
    assert "没有待确认" in lark.replies[0]


def test_change_phone_dry_run_sends_no_sms(tmp_path):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake, change_phone_dry=True)
    b._handle(CTX, "@_user_1 7725550001 改手机号 3015237486")
    assert fake.sms_captchas == [] and "试运行" in lark.replies[0]


def test_token_failure_note_to_owner_tells_how_to_get_a_new_token(tmp_path):
    from app.core.dms import DmsAuthError
    b, lark = bot(tmp_path, FakeDms())
    out = b.reset._error(DmsAuthError(401, "expired"), {"feature": "reset_pwd", "requester": "ou_1",
                                                         "chat_id": "oc_1", "message_id": "om_1", "dry_run": False})
    assert "Authorization" in out.owner_note and "DMS_TOKEN" in out.owner_note and "GET_DMS_TOKEN" in out.owner_note


def test_bot_wide_allowlist_blocks_everyone_else_before_touching_dms(tmp_path):
    fake = FakeDms()
    cfg = Config(status=FeatureCfg(True, False, ["oc_1"], []), reset=FeatureCfg(True, False, ["oc_1"], []),
                 reset_email_domains=["gofo.com"], bot_allowed_open_ids=["ou_it_member"])
    lark = FakeLark()
    b = StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "a.db")), lark)
    b._handle(CTX, "@_user_1 reset 7725550001 a@gofo.com")           # CTX requester is ou_1: not on the list
    assert lark.replies == ["你没有使用该机器人的权限。"] and not [c for c in lark.sent if c[0] == "interactive"]
    assert fake.resets == [] and fake.sends == []
    b._handle(Ctx("ou_it_member", "oc_1", "om_2"), "@_user_1 reset 7725550001 a@gofo.com")
    assert [c for c in lark.sent if c[0] == "interactive"]           # an allowed person gets the card


def test_bot_wide_allowlist_also_covers_change_phone(tmp_path):
    fake = FakeDms()
    cfg = Config(status=FeatureCfg(True, False, ["oc_1"], []), reset=FeatureCfg(True, False, ["oc_1"], []),
                 change_phone=FeatureCfg(True, False, ["oc_1"], []), bot_allowed_open_ids=["ou_it_member"])
    lark = FakeLark()
    b = StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "a.db")), lark)
    b._handle(CTX, "@_user_1 改手机号 7725550001 改为 7725550002")       # requester ou_1 is not on the list
    b._handle(CTX, "@_user_1 验证码 123456")
    assert lark.replies == ["你没有使用该机器人的权限。", "你没有使用该机器人的权限。"]
    assert fake.resets == [] and fake.sends == []


def test_reset_without_email_in_command_is_refused_before_any_search_or_card(tmp_path):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake)
    for text in ("@_user_1 重置 7725550001", "@_user_1 改密码 7725550001", "@_user_1 7725550001 reset"):
        b._handle(CTX, text)
    assert lark.sent == [] and len(lark.replies) == 3
    assert all("必须在指令里写" in r and "<邮箱>" in r for r in lark.replies)
    assert fake.resets == [] and fake.sends == [] and fake.calls == 0


def test_reset_with_email_any_order_and_new_keywords_gives_a_card(tmp_path):
    for text in ("@_user_1 改密码 a@gofo.com 7725550001", "@_user_1 7725550001 忘记密码 a@gofo.com",
                 "@_user_1 change password 7725550001 a@gofo.com"):
        fake = FakeDms()
        b, lark = bot(tmp_path, fake)
        b._handle(CTX, text)
        assert [k for k, _ in lark.sent] == ["interactive"], text


def _reset_person_bot(tmp_path, employee_no="GL502212", fail=False):
    fake = FakeDms()
    cfg = Config(status=FeatureCfg(True, False, ["oc_1"], []), reset=FeatureCfg(True, False, ["oc_1"], []),
                 query=FeatureCfg(True, False, ["oc_1"], []), reset_email_domains=["gofo.com"],
                 bot_allowed_open_ids=["ou_it_member"], reset_allowed_employee_nos=["GL502212"])
    lark = FakeLark(employee_no)
    if fail:
        def boom(open_id):
            raise RuntimeError("lark down")
        lark.employee_no = boom
    return StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "a.db")), lark), lark, fake


def _dm(sender, chat_type="p2p"):
    from types import SimpleNamespace as NS
    return NS(event=NS(sender=NS(sender_id=NS(open_id=sender)),
                       message=NS(chat_type=chat_type, chat_id="oc_dm", message_id="m1", mentions=[])))


def test_a_person_listed_by_employee_number_may_reset_and_nothing_else(tmp_path):
    b, lark, fake = _reset_person_bot(tmp_path)
    assert b._should_handle(_dm("ou_x")) is True                       # answered in a DM although not on the bot-wide list
    ctx = Ctx("ou_x", "oc_dm", "om_9", private=True)
    b._handle(ctx, "@_user_1 reset 7725550001 a@gofo.com")
    assert [c for c in lark.sent if c[0] == "interactive"]              # he gets the confirm card
    value = [c for c in lark.sent if c[0] == "interactive"][0][1]["elements"][1]["actions"][0]["value"]
    from types import SimpleNamespace as NS
    click = NS(event=NS(action=NS(value=value), operator=NS(open_id="ou_x"),
                        context=NS(open_chat_id="oc_dm", open_message_id="cardR")))
    assert "处理中" in b.on_card(click).toast.content                    # and may click it
    b._pool.shutdown(wait=True)
    assert fake.sends == [{"email": "a@gofo.com", "userId": "E0"}]
    n = len(lark.sent)
    b2, lark2, fake2 = _reset_person_bot(tmp_path)
    for text in ("@_user_1 查 7725550001", "@_user_1 离职 7725550001", "@_user_1 添加 7725550001 LDJ-M88 driver"):
        b2._handle(Ctx("ou_x", "oc_dm", "om_8", private=True), text)
    assert not [c for c in lark2.sent if c[0] == "interactive"] and fake2.resets == []      # every other feature stays shut
    assert "reset" in b2._help("ou_x", True) or "重置" in b2._help("ou_x", True)
    assert "离职" not in b2._help("ou_x", True)


def test_employee_number_not_listed_or_lark_error_means_no(tmp_path):
    for kw in ({"employee_no": "E100"}, {"fail": True}):
        b, lark, fake = _reset_person_bot(tmp_path, **kw)
        assert b._should_handle(_dm("ou_x")) is False
        b._handle(Ctx("ou_x", "oc_dm", "om_9", private=True), "@_user_1 reset 7725550001 a@gofo.com")
        assert not [c for c in lark.sent if c[0] == "interactive"] and fake.resets == []


def test_every_reset_use_is_on_record_and_the_report_filters_it(tmp_path, capsys):
    import sqlite3
    from app import oplog
    b, lark, fake = _reset_person_bot(tmp_path)
    b._handle(Ctx("ou_x", "oc_dm", "om_1", private=True), "@_user_1 reset 7725550001 a@gofo.com")
    b._handle(Ctx("ou_x", "oc_dm", "om_2", private=True), "@_user_1 重置 内部 7725550001 dry")
    b._handle(Ctx("ou_x", "oc_dm", "om_3", private=True), "@_user_1 查 7725550001")             # not a reset: not in the report
    rows = sqlite3.connect(tmp_path / "a.db").execute(
        "select requester_open_id, chat_id, message_id, ts_et, detail from audit "
        "where feature='reset_pwd' and event='requested' order by id").fetchall()
    assert [(r[0], r[1], r[2]) for r in rows] == [("ou_x", "oc_dm", "om_1"), ("ou_x", "oc_dm", "om_2")]
    assert all(r[3] for r in rows) and "dry=True" in rows[1][4]
    oplog.main(["oplog", "50", str(tmp_path / "a.db"), "--feature=reset_pwd", "--event=requested", "--days=1"])
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 2 and all("ou_x" in line and "reset_pwd/requested" in line for line in out)


def test_change_phone_card_click_goes_through_the_access_checks(tmp_path):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 7725550001 改手机号 3015237486")
    value = lark.sent[0][1]["elements"][1]["actions"][0]["value"]
    b.cfg = type(b.cfg)(**{**b.cfg.__dict__, "bot_allowed_open_ids": ["ou_other"]})     # ou_1 is no longer on the bot-wide list
    assert b.on_card(_card_click(value)).toast.type == "error"
    b._pool.shutdown(wait=True)
    assert fake.sms_captchas == []
