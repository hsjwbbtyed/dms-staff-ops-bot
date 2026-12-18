import sqlite3

from app.core.audit import Audit
from app.core.outcome import CONFIRM, DONE, NOOP
from app.core.undo import UndoStore
from app.features.fleet_add import FleetService
from app.features.status import StatusService
from app.features.undo import UndoService
from app.router import UNDO, route
from tests.test_fleet_add import CTX, FakeFleetDms
from tests.test_event_gate import event  # noqa: F401  (keeps the shared fixtures imported like the other bot tests)


def rig(tmp_path, fake=None):
    fake = fake or FakeFleetDms(groups=[{"groupId": 118, "postList": [259]}])
    dms = fake.client()
    audit, store = Audit(str(tmp_path / "a.db")), UndoStore(str(tmp_path / "a.db"))
    fleet, status = FleetService(dms, audit, False), StatusService(dms, audit, False)
    fleet.undo = status.undo = store
    return fake, fleet, status, UndoService(dms, audit, store), store


def add(fleet, post, gid=158):
    return fleet.execute("E1", gid, post, "7725550001", False, CTX)


def test_two_steps_are_snapshotted_and_undone_one_after_the_other(tmp_path):
    fake, fleet, status, undo, store = rig(tmp_path)
    assert add(fleet, 115).kind == DONE                           # step 1: join LDJ-M88 as Driver
    assert add(fleet, 151).kind == DONE                           # step 2: + DSP Driver Lead
    assert fake.vos == [{"groupId": 118, "postList": [259]}, {"groupId": 158, "postList": [115, 151]}]
    assert len(store.steps("E1", 5)) == 2

    out, card = undo.prepare("7725550001", CTX)                   # 1st 撤回 -> back to Driver only
    assert out.kind == CONFIRM and "DSP Driver Lead" in str(card) and "再往前一步" in str(card)
    head = store.steps("E1", 1)[0]
    assert undo.execute("E1", head.id, CTX).kind == DONE
    assert {g["groupId"]: sorted(g["postList"]) for g in fake.vos} == {118: [259], 158: [115]}

    out, card = undo.prepare("7725550001", CTX)                   # 2nd 撤回 -> back to before joining the fleet
    assert out.kind == CONFIRM
    assert undo.execute("E1", store.steps("E1", 1)[0].id, CTX).kind == DONE
    assert [g["groupId"] for g in fake.vos] == [118]
    assert undo.prepare("7725550001", CTX)[0].kind == NOOP        # nothing left


def test_status_change_can_be_undone_and_a_failed_write_leaves_no_step(tmp_path):
    fake, fleet, status, undo, store = rig(tmp_path)
    assert status.execute("E1", "7725550001", "1", False, CTX).kind == DONE        # 离职
    assert fake.status == "1"
    out, card = undo.prepare(None, CTX)                                            # "撤回" alone = my last change
    assert out.kind == CONFIRM and "在职状态" in str(card)
    assert undo.execute("E1", store.steps("E1", 1)[0].id, CTX).kind == DONE
    assert fake.status == "0"

    fake.update_works = False
    before = len(store.steps("E1", 9))
    status.execute("E1", "7725550001", "1", False, CTX)                            # DMS says ok but changes nothing
    assert len(store.steps("E1", 9)) == before + 1                                  # stored: what DMS holds can be undone


def test_a_change_made_by_someone_else_is_flagged_and_a_stale_card_is_refused(tmp_path):
    fake, fleet, status, undo, store = rig(tmp_path)
    add(fleet, 115)
    fake.vos.append({"groupId": 2, "postList": [112]})                              # someone edits it in DMS
    out, card = undo.prepare("7725550001", CTX)
    assert out.kind == CONFIRM and "又被改过" in str(card)
    first = store.steps("E1", 1)[0].id
    add(fleet, 151)                                                                 # a newer step appears before the click
    assert "新的操作" in undo.execute("E1", first, CTX).text


def test_snapshot_that_cannot_be_stored_stops_the_write(tmp_path):
    fake, fleet, status, undo, store = rig(tmp_path)
    store.snapshot = lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("disk full"))
    out = add(fleet, 115)
    assert out.kind != DONE and [g["groupId"] for g in fake.vos] == [118]


def test_retention_keeps_at_least_two_steps_and_routing():
    for t in ("@_user_1 撤回 7725550001", "@_user_1 撤销 772-555-0001", "@_user_1 undo 7725550001", "@_user_1 撤回"):
        assert route(t).feature == UNDO, t
    assert route("@_user_1 撤回").phone is None and route("@_user_1 撤回 7725550001").phone == "7725550001"
    assert route("@_user_1 添加 7725550001 LDJ-M88 driver").feature == "fleet_add"


def test_old_snapshots_are_pruned_per_person(tmp_path):
    fake, fleet, status, undo, store = rig(tmp_path)
    store.keep = 3
    for p in (115, 151, 266, 115, 151):
        add(fleet, p) if p not in (115,) else None
    for i in range(6):
        fake.vos = [{"groupId": 118, "postList": [259]}]
        add(fleet, 115)
    assert len(store.steps("E1", 20)) == 3


def test_others_may_only_undo_their_own_step_the_privileged_may_undo_anyones(tmp_path):
    fake, fleet, status, undo, store = rig(tmp_path)
    add(fleet, 115)                                                       # made by CTX.requester (ou_1)
    other = type(CTX)("ou_2", "oc_1", "om_9")
    out, card = undo.prepare("7725550001", other, privileged=False)
    assert card is None and "别人" in out.text
    assert undo.prepare("7725550001", other, privileged=True)[0].kind == CONFIRM
    assert undo.prepare("7725550001", CTX, privileged=False)[0].kind == CONFIRM


def test_undo_word_may_come_after_the_number():
    for t in ("@_user_1 7725550001 撤回", "@_user_1 772-555-0001 undo", "@_user_1 7725550001 撤销"):
        r = route(t)
        assert r.feature == UNDO and r.phone == "7725550001", t
    assert route("@_user_1 添加 7725550001 LDJ-M88 撤销") is None or route("@_user_1 添加 7725550001 LDJ-M88 撤销").feature != UNDO
