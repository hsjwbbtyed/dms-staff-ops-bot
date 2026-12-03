import pytest

from app.core.audit import Audit
from app.core.outcome import CONFIRM, DENIED, DONE, DRY, ESCALATE, INVALID, NOTFOUND, Ctx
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
    assert make(tmp_path, FakeDms()).prepare("77255", None, CTX)[0].kind == INVALID
    assert make(tmp_path, FakeDms(records=0)).prepare("7725550001", None, CTX)[0].kind == NOTFOUND
    assert make(tmp_path, FakeDms(records=2)).prepare("7725550001", None, CTX)[0].kind == ESCALATE
    assert make(tmp_path, FakeDms(status="1")).prepare("7725550001", None, CTX)[0].kind == DENIED
    assert make(tmp_path, FakeDms()).prepare("7725550001", "internal", CTX)[0].kind == DENIED


def test_external_reset_mails_requesters_email(tmp_path):
    fake = FakeDms()
    out = make(tmp_path, fake).execute("external", "E0", "1", "7725550001", CTX)
    assert out.kind == DONE and "me@gofo.com" in out.text
    assert fake.resets == ["E0"] and fake.sends == [{"email": "me@gofo.com", "userId": "E0"}]


def test_external_reset_dry_run_writes_nothing(tmp_path):
    fake = FakeDms()
    assert make(tmp_path, fake, dry=True).execute("external", "E0", "1", "7725550001", CTX).kind == DRY
    assert fake.resets == [] and fake.sends == []


@pytest.mark.parametrize("kw", [dict(employee_no=None), dict(email=None), dict(email="x@evil.com")])
def test_external_reset_unresolvable_email_escalates_and_never_resets(tmp_path, kw):
    fake = FakeDms()
    assert make(tmp_path, fake, **kw).execute("external", "E0", "1", "7725550001", CTX).kind == ESCALATE
    assert fake.resets == [] and fake.sends == []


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


def test_external_reset_end_to_end_with_real_lookup(tmp_path):
    fake = FakeDms(internal=[STAFF])
    out = real(tmp_path, fake).execute("external", "E0", "1", "7725550001", CTX)
    assert out.kind == DONE and fake.sends == [{"email": "me@gofo.com", "userId": "E0"}]


def test_external_reset_requester_not_in_dms_escalates(tmp_path):
    fake = FakeDms(internal=[])
    assert real(tmp_path, fake).execute("external", "E0", "1", "7725550001", CTX).kind == ESCALATE
    assert fake.resets == []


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
    assert real(tmp_path, both).prepare("8575550009", None, CTX)[0].kind == ESCALATE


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
