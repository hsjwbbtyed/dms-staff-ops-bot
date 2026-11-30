import json
from types import SimpleNamespace as NS

from app.bot import StaffOpsBot
from app.config import Config, FeatureCfg
from app.core.audit import Audit
from app.core.outcome import Ctx
from tests.helpers import FakeDms, FakeLark

CTX = Ctx("ou_1", "oc_1", "om_1")


def bot(tmp_path, fake, *, status_dry=False, reset_dry=False, owner="ou_1", status_open_ids=()):
    cfg = Config(status=FeatureCfg(True, status_dry, ["oc_1"], list(status_open_ids)),
                 reset=FeatureCfg(True, reset_dry, ["oc_1"], []), reset_email_domains=["gofo.com"],
                 owner_open_id=owner)
    lark = FakeLark()
    b = StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "a.db")), lark)
    b.reset.dms.find_internal_email_by_employee_no = lambda no: "me@gofo.com"
    return b, lark


def test_status_to_active_reacts_and_echoes(tmp_path):
    b, lark = bot(tmp_path, FakeDms(status="1"))
    b._handle(CTX, "@_user_1 改在职 7725550001")
    assert lark.reactions == ["om_1"] and "已由「离职」改为「在职」" in lark.replies[0] and lark.owner == []


def test_status_to_left_goes_through_card_then_reacts_on_original_message(tmp_path):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 改离职 (772)-555-0001")
    (msg_type, card), = lark.sent
    assert msg_type == "interactive" and fake.updates == [] and lark.reactions == [] and lark.replies == []
    value = card["elements"][1]["actions"][0]["value"]
    b._do_status("oc_1", "card1", "ou_1", value)
    assert fake.detail["status"] == "1" and lark.reactions == ["om_1"]          # original message, not the card
    assert "已由「在职」改为「离职」" in lark.replies[0] and "A B" in lark.replies[0]


def _click(b, value, clicker, card_msg="card1"):
    ev = NS(event=NS(action=NS(value=value), operator=NS(open_id=clicker),
                     context=NS(open_chat_id="oc_1", open_message_id=card_msg)))
    return b.on_card(ev).toast


def test_card_click_rules(tmp_path):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake, status_open_ids=["ou_other"])       # ou_other may use the feature, but is not the requester
    b._handle(CTX, "@_user_1 改离职 7725550001")
    value = lark.sent[0][1]["elements"][1]["actions"][0]["value"]
    t = _click(b, value, "ou_other")
    assert t.type == "error" and "只有发起人" in t.content and fake.updates == []
    t = _click(b, dict(value, requester="ou_stranger"), "ou_stranger")               # forged requester, not authorised
    assert t.type == "error" and "仅限管理员" in t.content and fake.updates == []
    t = _click(b, value, "ou_1")
    assert t.type == "info"
    b._pool.shutdown(wait=True)
    assert fake.detail["status"] == "1"
    assert _click(b, value, "ou_1").content == "已处理过，请勿重复点击。"            # double click is a no-op
    assert len(fake.updates) == 1


def test_status_is_owner_only(tmp_path):
    fake = FakeDms(status="1")
    b, lark = bot(tmp_path, fake)
    b._handle(Ctx("ou_stranger", "oc_1", "om_9"), "@_user_1 改在职 7725550001")
    assert "仅限管理员" in lark.replies[0] and fake.updates == [] and lark.reactions == []
    b2, lark2 = bot(tmp_path, FakeDms(status="1"), owner="")                      # no owner configured: nobody
    b2._handle(CTX, "@_user_1 改在职 7725550001")
    assert "尚未配置管理员" in lark2.replies[0]
    b3, lark3 = bot(tmp_path, FakeDms(status="1"), status_open_ids=["ou_helper"])   # extra allowed person
    b3._handle(Ctx("ou_helper", "oc_1", "om_8"), "@_user_1 改在职 7725550001")
    assert lark3.reactions == ["om_8"]


def test_owner_only_does_not_affect_reset(tmp_path):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake, owner="ou_someone_else")
    b._handle(Ctx("ou_1", "oc_1", "om_2"), "@_user_1 重置 7725550001")
    assert lark.sent and lark.sent[0][0] == "interactive"


def test_not_found_replies_without_bothering_owner(tmp_path):
    b, lark = bot(tmp_path, FakeDms(records=0))
    b._handle(CTX, "@_user_1 改离职 7725550001")
    assert lark.replies == ["7725550001 在外部员工里不存在（本功能只处理外部员工），请核对手机号后重发。"] and lark.owner == [] and lark.reactions == []


def test_anomaly_dms_owner(tmp_path):
    b, lark = bot(tmp_path, FakeDms(records=2))
    b._handle(CTX, "@_user_1 改离职 7725550001")
    assert len(lark.owner) == 1 and "需人工处理" in lark.owner[0] and lark.reactions == []


def test_feature_whitelist_is_separate(tmp_path):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake)
    b.cfg.reset.allowed_chat_ids.clear()
    b.cfg.reset.allowed_chat_ids.append("oc_other")
    b._handle(CTX, "@_user_1 重置 7725550001")
    assert "未开通" in lark.replies[0] and fake.resets == []
    b._handle(Ctx("ou_1", "oc_1", "om_2"), "@_user_1 改在职 7725550001")      # status itself is still allowed
    assert lark.reactions == ["om_2"]


def test_reset_flow_card_then_confirm(tmp_path):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 重置 7725550001")
    (msg_type, card), = lark.sent
    assert msg_type == "interactive" and fake.resets == []           # nothing happens before the click
    value = card["elements"][1]["actions"][0]["value"]
    b._do_reset("oc_1", "card1", "ou_1", value)
    assert fake.sends == [{"email": "me@gofo.com", "userId": "E0"}]
    assert "已发送到 me@gofo.com" in lark.sent[-1][1]["text"]


def test_help_and_missing_phone(tmp_path):
    b, lark = bot(tmp_path, FakeDms())
    b._handle(CTX, "@_user_1 你好")
    b._handle(CTX, "@_user_1 离职")
    assert "用法" in lark.replies[0] and "没有识别到手机号" in lark.replies[1]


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
    assert "试运行" in lark.sent[-1][1]["text"]


def test_reset_without_dry_keyword_still_really_resets_when_dry_run_off(tmp_path):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake, reset_dry=False)
    b._handle(CTX, "@_user_1 reset 7725550001 a@gofo.com")
    _, value = _card_value(lark)
    assert value["dry"] is False
    b._do_reset("oc_1", "om_card", "ou_1", value)
    assert fake.sends == [{"email": "a@gofo.com", "userId": "E0"}]


def test_token_failure_note_to_owner_tells_how_to_get_a_new_token(tmp_path):
    from app.core.dms import DmsAuthError
    b, lark = bot(tmp_path, FakeDms())
    out = b.reset._error(DmsAuthError(401, "expired"), {"feature": "reset_pwd", "requester": "ou_1",
                                                         "chat_id": "oc_1", "message_id": "om_1", "dry_run": False})
    assert "Authorization" in out.owner_note and "DMS_TOKEN" in out.owner_note and "GET_DMS_TOKEN" in out.owner_note


def test_multiple_phones_in_one_message_are_refused(tmp_path):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 改离职 7725550001 7725550002")
    assert "一次只处理一个" in lark.replies[0] and fake.updates == [] and lark.reactions == []
