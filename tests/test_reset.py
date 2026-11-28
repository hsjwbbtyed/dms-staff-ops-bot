import pytest

from app.core.audit import Audit
from app.core.dms import DmsNotSupported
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
    assert out.kind == DONE and "me***@gofo.com" in out.text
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


def test_internal_endpoints_not_captured_yet_escalate(tmp_path):
    fake = FakeDms()
    svc = ResetService(fake.client(), Audit(str(tmp_path / "a.db")), dry_run=False, internal_enabled=True,
                       email_domains=[], employee_no_of=lambda o: "E100")
    out = svc.execute("internal", "I1", "9", "7725550001", CTX)
    assert out.kind == ESCALATE and "尚未接入" in out.text
    with pytest.raises(DmsNotSupported):
        svc.dms.find_internal_email_by_employee_no("E100")
