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
    assert "工号 1" in out.text and "Driver" in out.text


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
    assert s.run("77255500", "1", False, CTX).kind == INVALID and fake.calls == 0
    out = s.run("7725550001", "1", False, CTX)
    assert out.kind == NOTFOUND and out.text == "7725550001 在内部、外部员工里都不存在，请核对手机号后重发。"


def test_escalations(tmp_path):
    assert svc(tmp_path, FakeDms(records=2))[0].run("7725550001", "1", False, CTX).kind == ESCALATE
    f = FakeDms(phone="9999999999")
    assert svc(tmp_path, f)[0].run("7725550001", "1", False, CTX).kind == ESCALATE and f.updates == []
    assert svc(tmp_path, FakeDms(update_works=False))[0].run("7725550001", "1", False, CTX).kind == ESCALATE


INTERNAL = dict(jobNumber="GL700509", userIdStr="I1", status="0", email="me@gofo.com", phone="8575550009")


def test_internal_only_is_found_but_not_written_until_endpoint_known(tmp_path):
    fake = FakeDms(records=0, internal=[INTERNAL])
    s, db = svc(tmp_path, fake)
    out = s.run("8575550009", "1", False, CTX)
    assert out.kind == ESCALATE and "内部员工" in out.text
    assert fake.updates == [] and "attempt" not in events(db) and "not_supported" in events(db)
    dry = svc(tmp_path, FakeDms(records=0, internal=[INTERNAL]), dry=True)[0].run("8575550009", "1", False, CTX)
    assert dry.kind == DRY and "尚未接入" in dry.text


def test_internal_write_path_when_supported(tmp_path):
    fake = FakeDms(records=0, internal=[INTERNAL])
    s, db = svc(tmp_path, fake)
    s.dms.INTERNAL_UPDATE_SUPPORTED = True
    s.dms.update_internal = lambda detail, status: INTERNAL.update(status=status)
    try:
        out = s.run("8575550009", "1", False, CTX)
    finally:
        INTERNAL["status"] = "0"
    assert out.kind == DONE and "内部员工工号" in out.text and events(db) == ["attempt", "ok"]


def test_phone_in_both_tabs_escalates(tmp_path):
    fake = FakeDms(records=1, phone="8575550009", internal=[INTERNAL])
    s, _ = svc(tmp_path, fake)
    out = s.run("8575550009", "1", False, CTX)
    assert out.kind == ESCALATE and "内部/外部" in out.text and fake.updates == []
