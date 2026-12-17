import pytest

from app.core.audit import Audit
from app.core.outcome import CHOOSE, CONFIRM, DENIED, DONE, DRY, ESCALATE, INVALID, NOTFOUND, Ctx
from app.features.reset_pwd import ResetService
from tests.helpers import FakeDms

CTX = Ctx("ou_1", "oc_1", "om_1")


def make(tmp_path, fake, *, dry=False, employee_no="E100", email="me@gofo.com", internal=False):
    dms = fake.client()
    dms.find_internal_email_by_employee_no = lambda no: email if no == "E100" else None
    return ResetService(dms, Audit(str(tmp_path / "a.db")), dry_run=dry, internal_enabled=internal,
                        email_domains=["gofo.com"], employee_no_of=lambda oid: employee_no)


def test_prepare_find_one_active(tmp_path):
    out, staff = make(tmp_path, FakeDms()).prepare("7725550001", None, CTX)
    assert out.kind == CONFIRM and staff.kind == "external" and staff.user_id_str == "E0"


def test_prepare_rejections(tmp_path):
    assert make(tmp_path, FakeDms()).prepare("abc", None, CTX)[0].kind == INVALID                     # no digits at all
    assert make(tmp_path, FakeDms(records=0)).prepare("77255", None, CTX)[0].kind == NOTFOUND        # any digits are searched
    assert make(tmp_path, FakeDms(records=0)).prepare("7725550001", None, CTX)[0].kind == NOTFOUND
    assert make(tmp_path, FakeDms(records=2)).prepare("7725550001", None, CTX)[0].kind == CHOOSE        # two active: pick one
    assert make(tmp_path, FakeDms(status="1")).prepare("7725550001", None, CTX)[0].kind == DENIED
    assert make(tmp_path, FakeDms()).prepare("7725550001", "internal", CTX)[0].kind == DENIED


def test_external_reset_mails_the_typed_email(tmp_path):
    fake = FakeDms()
    out = make(tmp_path, fake).execute("external", "E0", "1", "7725550001", CTX, email_override="Boss@Gofo.com")
    assert out.kind == DONE and "boss@gofo.com" in out.text
    assert fake.resets == ["E0"] and fake.sends == [{"email": "boss@gofo.com", "userId": "E0"}]


def test_external_reset_dry_run_writes_nothing(tmp_path):
    fake = FakeDms()
    out = make(tmp_path, fake, dry=True).execute("external", "E0", "1", "7725550001", CTX, email_override="a@gofo.com")
    assert out.kind == DRY and fake.resets == [] and fake.sends == []


def test_external_reset_without_a_typed_email_is_refused_and_never_resets(tmp_path):
    """No fallback to the requester's own mailbox any more (a stale card, or a hand-made click, cannot bypass it)."""
    fake = FakeDms()
    out = make(tmp_path, fake).execute("external", "E0", "1", "7725550001", CTX)
    assert out.kind == DENIED and "必须在指令里写" in out.text
    assert fake.resets == [] and fake.sends == []


def test_external_reset_typed_email_outside_the_domains_is_refused(tmp_path):
    fake = FakeDms()
    out = make(tmp_path, fake).execute("external", "E0", "1", "7725550001", CTX, email_override="x@evil.com")
    assert out.kind == DENIED and fake.resets == [] and fake.sends == []


STAFF = dict(jobNumber="GL700509", userIdStr="I1", status="0", email="me@gofo.com", phone="8575550009")


def real(tmp_path, fake, internal=True):
    """ResetService wired to the real DmsClient internal methods (no monkeypatching)."""
    return ResetService(fake.client(), Audit(str(tmp_path / "a.db")), dry_run=False, internal_enabled=internal,
                        email_domains=["gofo.com"], employee_no_of=lambda o: "GL700509")


def test_email_lookup_by_employee_no_exact_match_only(tmp_path):
    dms = FakeDms(internal=[STAFF, dict(STAFF, jobNumber="GL7005091", userIdStr="I2", email="x@gofo.com")]).client()
    assert dms.find_internal_email_by_employee_no("GL700509") == "me@gofo.com"      # fuzzy hit ignored
    assert dms.find_internal_email_by_employee_no("gl700509") == "me@gofo.com"      # case-insensitive
    assert dms.find_internal_email_by_employee_no("GL700") is None                  # no partial match
    assert dms.find_internal_email_by_employee_no("") is None


def test_email_lookup_rejects_inactive_and_duplicates(tmp_path):
    assert FakeDms(internal=[dict(STAFF, status="1")]).client().find_internal_email_by_employee_no("GL700509") is None
    dup = FakeDms(internal=[STAFF, dict(STAFF, userIdStr="I2")]).client()
    with pytest.raises(Exception, match="share jobNumber"):
        dup.find_internal_email_by_employee_no("GL700509")


def test_internal_prepare_and_reset_has_no_send_step(tmp_path):
    fake = FakeDms(records=0, internal=[STAFF])
    svc = real(tmp_path, fake)
    out, staff = svc.prepare("8575550009", None, CTX)
    assert out.kind == CONFIRM and staff.kind == "internal" and staff.user_id_str == "I1"
    done = svc.execute("internal", "I1", "9", "8575550009", CTX)
    assert done.kind == DONE and fake.resets == ["I1"] and fake.sends == []


def test_internal_search_off_by_default_and_ambiguity(tmp_path):
    assert real(tmp_path, FakeDms(records=0, internal=[STAFF]), internal=False).prepare("8575550009", None, CTX)[0].kind == NOTFOUND
    both = FakeDms(records=1, phone="8575550009", internal=[STAFF])        # same phone in external AND internal
    assert real(tmp_path, both).prepare("8575550009", None, CTX)[0].kind == CHOOSE


def test_prepare_rejects_fuzzy_phone_mismatch(tmp_path):
    fake = FakeDms(phone="7725559999")        # search returns a record whose real phone differs
    assert make(tmp_path, fake).prepare("7725550001", None, CTX)[0].kind == ESCALATE


def test_profile_email_preferred_over_employee_no(tmp_path):
    r = make(tmp_path, FakeDms(), employee_no=None)
    r.profile_email_of = lambda oid: "me@gofo.com"
    assert r._requester_email(Ctx(requester="ou_x", chat_id="oc_x", message_id="om_x"))[0] == "me@gofo.com"
    r.profile_email_of = lambda oid: "x@evil.com"
    email, problem = r._requester_email(Ctx(requester="ou_x", chat_id="oc_x", message_id="om_x"))
    assert not email and "域名" in problem


def test_email_map_is_sole_source_when_configured(tmp_path):
    r = make(tmp_path, FakeDms())
    r.profile_email_of = lambda oid: "me@gofo.com"       # must be ignored once a map exists
    r.email_map = {"ou_ok": "ok@gofo.com"}
    ctx = lambda o: Ctx(requester=o, chat_id="oc_x", message_id="om_x")
    assert r._requester_email(ctx("ou_ok"))[0] == "ok@gofo.com"
    email, problem = r._requester_email(ctx("ou_other"))
    assert not email and "登记" in problem
    r.email_map = {"ou_bad": "x@evil.com"}
    assert not r._requester_email(ctx("ou_bad"))[0]


def test_email_override_is_used_instead_of_requesters(tmp_path):
    fake = FakeDms()
    out = make(tmp_path, fake).execute("external", "E0", "1", "7725550001", CTX, "Other@Gofo.com")
    assert out.kind == DONE and "other@gofo.com" in out.text
    assert fake.sends == [{"email": "other@gofo.com", "userId": "E0"}]


def test_email_override_outside_allowed_domains_is_denied_and_never_resets(tmp_path):
    fake = FakeDms()
    svc = make(tmp_path, fake)
    assert svc.check_target_email("x@evil.com", "7725550001", CTX).kind == DENIED
    assert svc.check_target_email("x@gofo.com", "7725550001", CTX) is None
    assert svc.execute("external", "E0", "1", "7725550001", CTX, "x@evil.com").kind == DENIED
    assert fake.resets == [] and fake.sends == []


def test_email_map_lookup_ignores_open_id_case(tmp_path):
    r = make(tmp_path, FakeDms())
    r.email_map = {"ou_abc": "ok@gofo.com"}
    assert r._requester_email(Ctx(requester="OU_ABC", chat_id="oc_x", message_id="om_x"))[0] == "ok@gofo.com"


def test_reset_by_employee_number_finds_the_internal_employee_exactly(tmp_path):
    fake = FakeDms(internal=[{"jobNumber": "512951", "userIdStr": "I1", "status": "0", "email": "x@gofo.com", "phone": "7725550009"},
                             {"jobNumber": "5129511", "userIdStr": "I2", "status": "0", "email": "y@gofo.com", "phone": "7725550008"}])
    s = make(tmp_path, fake, internal=True)
    out, staff = s.prepare_job("512951", CTX)                  # the fuzzy box also returns 5129511: only the exact one counts
    assert out.kind == CONFIRM and staff.user_id_str == "I1" and staff.kind == "internal" and staff.phone == "7725550009"
    assert s.prepare_job("999999", CTX)[0].kind == NOTFOUND
    assert make(tmp_path, fake, internal=False).prepare_job("512951", CTX)[0].kind == DENIED     # INTERNAL_ENABLED is off
    gone = FakeDms(internal=[{"jobNumber": "700001", "userIdStr": "I3", "status": "1", "email": "z@gofo.com", "phone": "7725550007"}])
    assert make(tmp_path, gone, internal=True).prepare_job("700001", CTX)[0].kind == DENIED       # not 在职


def test_reset_by_employee_number_routing():
    from app.router import RESET, route
    for t in ("reset 512951", "重置 512951", "重置 工号 512951", "reset internal 512951", "512951 重置"):
        r = route("@_user_1 " + t)
        assert (r.feature, r.job, r.phone, r.kind_hint) == (RESET, "512951", None, "internal"), t
    assert route("@_user_1 reset gl700509").job == "GL700509"
    assert route("@_user_1 reset 7725550001").job == "" and route("@_user_1 reset 7725550001").phone == "7725550001"


def test_same_phone_in_two_accounts_skips_the_one_who_left(tmp_path):
    left_external = FakeDms(records=1, status="1", phone="8575550009", internal=[STAFF])   # external 离职, internal 在职
    out, staff = real(tmp_path, left_external).prepare("8575550009", None, CTX)
    assert out.kind == CONFIRM and staff.kind == "internal" and staff.user_id_str == "I1"
    both_left = FakeDms(records=1, status="1", phone="8575550009", internal=[dict(STAFF, status="1")])
    out, _ = real(tmp_path, both_left).prepare("8575550009", None, CTX)
    assert out.kind == DENIED and "没有可重置的在职账号" in out.text and "8575550009" in out.text    # listed in plain text
    two_active = FakeDms(records=1, phone="8575550009", internal=[STAFF])
    out, cands = real(tmp_path, two_active).prepare("8575550009", None, CTX)
    assert out.kind == CHOOSE and [c.staff.kind for c in cands] == ["external", "internal"]    # nothing guessed: pick
    assert all("*" not in c.staff.phone and c.staff.phone for c in cands)                    # real numbers, no stars


def test_choice_card_shows_plain_text_one_click_only_and_requester_only(tmp_path):
    from tests.test_bot import bot
    fake = FakeDms(records=1, phone="8575550009", internal=[STAFF])
    b, lark = bot(tmp_path, fake)
    b.reset.internal_enabled = True
    b._handle(CTX, "@_user_1 reset 8575550009 me@gofo.com")
    (kind, card), = lark.sent
    assert kind == "interactive" and card["header"]["title"]["content"] == "重置密码：选择账号"
    body = card["elements"][0]["text"]["content"]
    assert "8575550009" in body and "*" not in body.replace("**", "")            # real number, no masking stars
    actions = card["elements"][1]["actions"]
    assert [a["value"]["kind"] for a in actions[:2]] == ["external", "internal"] and actions[2]["value"]["act"] == "cancel"
    assert len({a["value"]["nonce"] for a in actions[:2]}) == 1 and all(a["value"]["ts"] for a in actions[:2])
    click = lambda v, who="ou_1": __import__("types").SimpleNamespace(event=__import__("types").SimpleNamespace(   # noqa: E731
        action=__import__("types").SimpleNamespace(value=v), operator=__import__("types").SimpleNamespace(open_id=who),
        context=__import__("types").SimpleNamespace(open_chat_id="oc_1", open_message_id="cardC")))
    assert "只有发起人" in b.on_card(click(actions[1]["value"], "ou_evil")).toast.content
    assert "处理中" in b.on_card(click(actions[1]["value"])).toast.content
    assert "已处理过" in b.on_card(click(actions[0]["value"])).toast.content          # the other button is dead now
    b._pool.shutdown(wait=True)
    assert fake.resets == ["I1"] and fake.sends == []                                  # only the internal one was reset


def test_typed_mailbox_may_be_gmail_or_outlook_but_not_other_domains(tmp_path):
    s = make(tmp_path, FakeDms())
    for ok in ("a@gmail.com", "B@Outlook.com", "c@gofo.com"):
        assert s.check_target_email(ok, "7725550001", CTX) is None
    out = s.check_target_email("x@evil.com", "7725550001", CTX)
    assert out.kind == DENIED and "gmail.com" in out.text and "outlook.com" in out.text
    # the extra domains only apply to a mailbox typed in the command; set empty they switch off
    only = ResetService(FakeDms().client(), Audit(str(tmp_path / "b.db")), dry_run=False, internal_enabled=False,
                        email_domains=["gofo.com"], employee_no_of=lambda o: "E1", target_email_domains=[])
    assert only.check_target_email("a@gmail.com", "7725550001", CTX).kind == DENIED


def test_a_hand_typed_account_of_any_length_can_be_reset(tmp_path):
    for n in ("20250000001", "202500000011234"):
        fake = FakeDms(phone=n)
        out, staff = make(tmp_path, fake).prepare(n, None, CTX)
        assert out.kind == CONFIRM and staff.user_id_str == "E0", n
