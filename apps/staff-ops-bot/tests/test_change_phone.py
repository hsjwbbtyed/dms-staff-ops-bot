from app.core.audit import Audit
from app.core.outcome import DENIED, DONE, DRY, ESCALATE, INVALID, NOTFOUND, Ctx
from app.features.change_phone import ChangePhoneService
from tests.helpers import FakeDms

CTX = Ctx("ou_1", "oc_1", "om_1")


def make(tmp_path, fake, *, dry=False, now=lambda: 1000.0):
    return ChangePhoneService(fake.client(), Audit(str(tmp_path / "a.db")), dry_run=dry, now=now)


def test_start_sends_captcha_and_stores_pending(tmp_path):
    fake = FakeDms()
    svc = make(tmp_path, fake)
    out, card = svc.start("7725550001", "3015237486", CTX)
    assert out.kind == DONE and card is None and "验证码已发送" in out.text
    assert fake.sms_captchas == [{"appid": "web", "areaCode": "+1", "phone": "3015237486"}]
    assert (CTX.chat_id, CTX.requester) in svc._pending


def test_start_rejections(tmp_path):
    assert make(tmp_path, FakeDms()).start("abc", "3015237486", CTX)[0].kind == INVALID        # no digits at all
    assert make(tmp_path, FakeDms()).start("7725550001", "", CTX)[0].kind == INVALID
    assert make(tmp_path, FakeDms()).start("7725550001", "7725550001", CTX)[0].kind == INVALID
    assert make(tmp_path, FakeDms(records=0)).start("7725550001", "3015237486", CTX)[0].kind == NOTFOUND
    assert make(tmp_path, FakeDms(records=2)).start("7725550001", "3015237486", CTX)[0].kind == ESCALATE
    assert make(tmp_path, FakeDms(status="1")).start("7725550001", "3015237486", CTX)[0].kind == DENIED
    mismatch = FakeDms(phone="7725559999")       # search hit's real phone disagrees with the query
    assert make(tmp_path, mismatch).start("7725550001", "3015237486", CTX)[0].kind == ESCALATE


def test_start_dry_run_sends_no_sms_and_stores_nothing(tmp_path):
    fake = FakeDms()
    svc = make(tmp_path, fake, dry=True)
    out, card = svc.start("7725550001", "3015237486", CTX)
    assert out.kind == DRY and card is None
    assert fake.sms_captchas == [] and not svc._pending


def test_new_phone_already_in_use_returns_card_not_text(tmp_path):
    fake = FakeDms(extra_external=[{"userIdStr": "E9", "userNo": "9", "phone": "3015237486", "status": "0"}])
    svc = make(tmp_path, fake)
    out, card = svc.start("7725550001", "3015237486", CTX)
    assert out.kind == DENIED and card is not None
    assert card["header"]["title"]["content"] == "改手机号 - 无法修改"
    assert "9" in card["elements"][0]["text"]["content"]
    assert fake.sms_captchas == [] and not svc._pending


def test_fuzzy_duplicate_hit_that_does_not_match_full_phone_is_not_blocked(tmp_path):
    # the search for the new number returns a record, but its real (detail) phone differs -> not a real dup
    fake = FakeDms(extra_external=[{"userIdStr": "E9", "userNo": "9", "phone": "3015239999", "status": "0"}])
    svc = make(tmp_path, fake)
    out, card = svc.start("7725550001", "3015237486", CTX)
    assert out.kind == DONE and card is None


def test_confirm_without_pending_is_invalid(tmp_path):
    assert make(tmp_path, FakeDms()).confirm("1481", CTX).kind == INVALID
    assert make(tmp_path, FakeDms()).confirm("", CTX).kind == INVALID


def test_confirm_happy_path_updates_phone_and_clears_pending(tmp_path):
    fake = FakeDms()
    svc = make(tmp_path, fake)
    svc.start("7725550001", "3015237486", CTX)
    out = svc.confirm("1481", CTX)
    assert out.kind == DONE and "7725550001" in out.text and "3015237486" in out.text
    assert fake.phone_updates and fake.phone_updates[0]["phoneCaptcha"] == "1481"
    assert fake.phone_updates[0]["phoneNumber"] == "3015237486"
    assert (CTX.chat_id, CTX.requester) not in svc._pending
    assert svc.confirm("1481", CTX).kind == INVALID       # already consumed


def test_pending_expires(tmp_path):
    clock = [1000.0]
    fake = FakeDms()
    svc = make(tmp_path, fake, now=lambda: clock[0])
    svc.start("7725550001", "3015237486", CTX)
    clock[0] += 601
    assert svc.confirm("1481", CTX).kind == INVALID
    assert fake.phone_updates == []


def test_confirm_verify_failed_escalates(tmp_path):
    fake = FakeDms(update_works=False)
    svc = make(tmp_path, fake)
    svc.start("7725550001", "3015237486", CTX)
    out = svc.confirm("1481", CTX)
    assert out.kind == ESCALATE
