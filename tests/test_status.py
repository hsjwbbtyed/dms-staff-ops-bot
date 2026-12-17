from app.core.audit import Audit
from app.core.outcome import DONE, DRY, ESCALATE, INVALID, NOOP, NOTFOUND, Ctx
from app.features.status import StatusService
from tests.helpers import FakeDms

CTX = Ctx("ou_1", "oc_1", "om_1")


def svc(tmp_path, fake, dry=False):
    return StatusService(fake.client(), Audit(str(tmp_path / "a.db")), dry), tmp_path / "a.db"


def events(db):
    import sqlite3
    return [r[0] for r in sqlite3.connect(db).execute("select event from audit order by id")]


def test_change_to_left_and_audit_order(tmp_path):
    fake = FakeDms()
    s, db = svc(tmp_path, fake)
    out = s.run("7725550001", "1", False, CTX)
    assert out.kind == DONE and fake.detail["status"] == "1" and fake.updates[0]["status"] == "1"
    assert events(db) == ["attempt", "ok"]
    assert "员工ID 1" in out.text and "Driver" in out.text


def test_noop_and_dry_run_never_write(tmp_path):
    fake = FakeDms(status="1")
    s, db = svc(tmp_path, fake)
    assert s.run("7725550001", "1", False, CTX).kind == NOOP and fake.updates == []
    for global_dry, force in [(True, False), (False, True)]:
        fake = FakeDms()
        s, _ = svc(tmp_path, fake, dry=global_dry)
        assert s.run("7725550001", "1", force, CTX).kind == DRY and fake.updates == []


def test_bad_phone_never_hits_dms_and_notfound(tmp_path):
    fake = FakeDms(records=0)
    s, _ = svc(tmp_path, fake)
    assert s.run("abc", "1", False, CTX).kind == INVALID and fake.calls == 0                      # no digits: never hits DMS
    out = s.run("7725550001", "1", False, CTX)
    assert out.kind == NOTFOUND and out.text == "7725550001 不存在，请核对手机号后重发。"


def test_escalations(tmp_path):
    assert svc(tmp_path, FakeDms(records=2))[0].run("7725550001", "1", False, CTX).kind == INVALID     # two accounts, both active: say which
    f = FakeDms(phone="9999999999")
    assert svc(tmp_path, f)[0].run("7725550001", "1", False, CTX).kind == ESCALATE and f.updates == []
    assert svc(tmp_path, FakeDms(update_works=False))[0].run("7725550001", "1", False, CTX).kind == ESCALATE


def test_a_hand_typed_account_of_any_length_is_searched_and_changed_as_typed(tmp_path):
    for n in ("20250000001", "202500000011234", "12345678901"):
        fake = FakeDms(phone=n)
        s, _ = svc(tmp_path, fake)
        out = s.run(n, "1", False, CTX)
        assert out.kind == DONE and fake.detail["status"] == "1", n


def test_a_long_number_is_never_taken_for_a_different_account(tmp_path):
    fake = FakeDms(phone="30250000001")                 # the hit's real number differs only in its first digit
    out = svc(tmp_path, fake)[0].run("20250000001", "1", False, CTX)
    assert out.kind == ESCALATE and fake.updates == []
