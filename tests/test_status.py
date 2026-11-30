import sqlite3
import time

import pytest

from app.core.audit import Audit
from app.core.outcome import CONFIRM, DENIED, DONE, DRY, ESCALATE, INVALID, NOOP, NOTFOUND, Ctx
from app.features.status import CONFIRM_TTL_S, StatusService, confirm_card
from tests.helpers import FakeDms

CTX = Ctx("ou_1", "oc_1", "om_1")
P = "7725550001"


def svc(tmp_path, fake, dry=False):
    return StatusService(fake.client(), Audit(str(tmp_path / "a.db")), dry), tmp_path / "a.db"


def events(db):
    return [r[0] for r in sqlite3.connect(db).execute("select event from audit order by id")]


# ------------------------------------------------------------------ 改在职: immediate
def test_to_active_is_immediate_with_undo_hint(tmp_path):
    fake = FakeDms(status="1")
    s, db = svc(tmp_path, fake)
    out = s.run(P, "0", False, CTX)
    assert out.kind == DONE and fake.detail["status"] == "0" and fake.updates[0]["status"] == "0"
    assert events(db) == ["attempt", "ok"]
    assert "已由「离职」改为「在职」" in out.text and f"如需撤销，回复：@我 改离职 {P}" in out.text


# ------------------------------------------------------------------ 改离职: card first
def test_to_left_needs_confirmation_and_writes_nothing_yet(tmp_path):
    fake = FakeDms()
    s, db = svc(tmp_path, fake)
    out = s.run(P, "1", False, CTX)
    assert out.kind == CONFIRM and fake.updates == [] and events(db) == ["confirm_requested"]
    assert out.data["name"] == "A B" and out.data["phone"] == P and out.data["frm"] == "在职"


def test_card_echoes_name_and_phone_and_carries_ids(tmp_path):
    s, _ = svc(tmp_path, FakeDms())
    card = confirm_card(s.run(P, "1", False, CTX).data, "ou_1", "oc_1")
    text = card["elements"][0]["text"]["content"]
    assert "A B" in text and "(772) 555-0001" in text and "离职" in text
    v = card["elements"][1]["actions"][0]["value"]
    assert v["act"] == "status" and v["requester"] == "ou_1" and v["src"] == "om_1" and v["phone"] == P


def test_confirm_writes_and_verifies(tmp_path):
    fake = FakeDms()
    s, db = svc(tmp_path, fake)
    data = s.run(P, "1", False, CTX).data
    out = s.confirm(data["uid"], P, "1", CTX, time.time())
    assert out.kind == DONE and fake.detail["status"] == "1" and "A B" in out.text
    assert events(db) == ["confirm_requested", "attempt", "ok"] and f"改在职 {P}" in out.text


def test_confirm_rechecks_everything(tmp_path):
    fake = FakeDms()
    s, db = svc(tmp_path, fake)
    uid = s.run(P, "1", False, CTX).data["uid"]
    assert s.confirm(uid, P, "1", CTX, time.time() - CONFIRM_TTL_S - 5).kind == DENIED      # expired card
    fake.detail["status"] = "1"                                                             # changed meanwhile
    assert s.confirm(uid, P, "1", CTX, time.time()).kind == NOOP and fake.updates == []
    fake.detail.update(status="0", phoneNumber="9999999999")                                # phone changed
    assert s.confirm(uid, P, "1", CTX, time.time()).kind == ESCALATE and fake.updates == []


def test_confirm_respects_global_dry_run(tmp_path):
    fake = FakeDms()
    s, _ = svc(tmp_path, fake, dry=True)
    assert s.confirm("E0", P, "1", CTX, time.time()).kind == DRY and fake.updates == []


# ------------------------------------------------------------------ preview / no-op / input
def test_dry_run_and_noop_never_write(tmp_path):
    fake = FakeDms(status="1")
    s, _ = svc(tmp_path, fake)
    assert s.run(P, "1", False, CTX).kind == NOOP and fake.updates == []
    for global_dry, force in [(True, False), (False, True)]:
        for status in ("0", "1"):
            fake = FakeDms(status="1" if status == "0" else "0")
            s, _ = svc(tmp_path, fake, dry=global_dry)
            out = s.run(P, status, force, CTX)
            assert out.kind == DRY and fake.updates == [] and "A B" in out.text and "(772) 555-0001" in out.text


def test_bad_phone_never_hits_dms_and_notfound(tmp_path):
    fake = FakeDms(records=0)
    s, _ = svc(tmp_path, fake)
    assert s.run("77255500", "1", False, CTX).kind == INVALID and fake.calls == 0
    out = s.run(P, "1", False, CTX)
    assert out.kind == NOTFOUND and "外部员工里不存在" in out.text and P in out.text


def test_internal_staff_are_out_of_scope(tmp_path):
    internal = dict(jobNumber="GL700509", userIdStr="I1", status="0", email="me@gofo.com", phone="8575550009")
    fake = FakeDms(records=0, internal=[internal])
    s, db = svc(tmp_path, fake)
    out = s.run("8575550009", "1", False, CTX)
    assert out.kind == NOTFOUND and "只处理外部员工" in out.text and fake.updates == [] and events(db) == ["not_found"]


def test_data_problems_escalate(tmp_path):
    assert svc(tmp_path, FakeDms(records=2))[0].run(P, "1", False, CTX).kind == ESCALATE      # 1:1 violated
    f = FakeDms(phone="9999999999")
    assert svc(tmp_path, f)[0].run(P, "1", False, CTX).kind == ESCALATE and f.updates == []


# ------------------------------------------------------------------ write failures
def test_verify_failure_escalates(tmp_path):
    fake = FakeDms(status="1", update_works=False)
    out = svc(tmp_path, fake)[0].run(P, "0", False, CTX)
    assert out.kind == ESCALATE and "不符" in out.owner_note


def test_save_errors_report_the_real_state(tmp_path):
    fake = FakeDms(status="1", update_mode="fail")                    # request failed, nothing applied
    s, db = svc(tmp_path, fake)
    out = s.run(P, "0", False, CTX)
    assert out.kind == ESCALATE and "DMS 当前状态：离职" in out.owner_note and "write_error" in events(db)
    fake = FakeDms(status="1", update_mode="lands_then_fail")         # applied, but we saw an error
    s, db = svc(tmp_path, fake)
    out = s.run(P, "0", False, CTX)
    assert out.kind == DONE and fake.detail["status"] == "0" and "write_error" in events(db) and "ok" in events(db)


def test_unreadable_after_write_escalates_instead_of_claiming_success(tmp_path):
    fake = FakeDms(status="1", detail_fails_after_update=True)
    out = svc(tmp_path, fake)[0].run(P, "0", False, CTX)
    assert out.kind == ESCALATE and "读取失败" in out.owner_note


def test_update_retries_once_on_rate_limit():
    import httpx
    from app.core.dms import DmsClient, StaticTokenProvider
    from tests.helpers import DETAIL
    calls, slept = [], []

    def handler(req):
        calls.append(1)
        body = {"code": 1100020, "msg": "请求频繁", "data": None} if len(calls) == 1 else {"code": 200, "data": True}
        return httpx.Response(200, json=body)

    c = DmsClient("https://x/prod-api", "t", StaticTokenProvider("t"), transport=httpx.MockTransport(handler),
                  rate_limit_wait_s=30, sleep=slept.append)
    c.update_external(DETAIL, "1")
    assert slept == [30] and len(calls) == 2
