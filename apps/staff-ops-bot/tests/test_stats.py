from app.core.audit import Audit
from app.stats import report


def test_report_counts_others_self_and_skips_dry_run(tmp_path):
    p = str(tmp_path / "a.db")
    a = Audit(p)
    for who, msg, ev, dry in [("ou_a", "m1", "requested", False), ("ou_a", "m1", "ok", False),
                              ("ou_b", "m2", "ok", True), ("ou_me", "m3", "ok", False),
                              ("ou_a", "m4", "ok", False)]:
        a.log(feature="status", event=ev, requester=who, chat_id="c", message_id=msg, dry_run=dry)
    a.log(feature="query", event="ok", requester="ou_b", chat_id="c", message_id="m5")
    out = report(p, exclude={"ou_me"})
    row = [l for l in out.splitlines() if l.startswith("status")][0].split()
    assert row[1:] == ["3", "1", "2", "2", "1"]          # calls: others 3 (m1,m2,m4) / self 1; people 2; ok others 2 / self 1
    q = [l for l in out.splitlines() if l.startswith("query")][0].split()
    assert q[-2:] == ["0", "0"]                          # a query is a call, never a change


def test_every_snapshot_keeps_the_full_raw_record(tmp_path, capsys):
    import json
    from app.backup import main
    from app.core.undo import UndoStore
    p = str(tmp_path / "u.db")
    u = UndoStore(p)
    detail = {"userNo": "E1", "status": "1", "phoneNumber": "7725550001", "extra": {"deep": [1, 2]},
              "baseUserGroupsInfoVOS": [{"groupId": 1, "postList": [5]}]}
    sid = u.snapshot("fleet_add", "ou_1", "U1", detail, "swap A->B")
    u.applied(sid, detail)
    for _ in range(15):                                   # the undo table prunes to KEEP rows, the backup does not
        u.applied(u.snapshot("fleet_add", "ou_1", "U1", detail, "x"), detail)
    main(["x", f"--db={p}", "--user-no=E1"])
    assert len(capsys.readouterr().out.strip().splitlines()) == 16
    main(["x", f"--db={p}", "--show=1"])
    assert json.loads(capsys.readouterr().out)["extra"] == {"deep": [1, 2]}


def test_drivers_are_found_by_phone_or_name_and_exported_by_name(tmp_path, capsys):
    import os
    from app.backup import main
    from app.core.tasks import TaskBackup

    class D:
        def driver_tasks(self, i): return [{"id": 1}]
        def task_waybills(self, t): return [{"waybillNo": "W1"}]
    p = str(tmp_path / "t.db")
    tb = TaskBackup(D(), p)
    tb.save("fleet_add", "ou_1", {"userId": 7, "userNo": "7", "userName": "Xuran  You", "phoneNumber": "7725550001"}, "swap")
    tb.save("fleet_add", "ou_1", {"userId": 8, "userNo": "8", "userName": "Other One", "phoneNumber": "9996660002"}, "swap")
    for args, n in ((["--phone=(772) 555-0001"], 1), (["--phone=0002"], 1), (["--name=xuran"], 1), (["--name=o"], 2), ([], 2)):
        main(["x", "--tasks", f"--db={p}", *args])
        assert len(capsys.readouterr().out.strip().splitlines()) == n, args
    out = str(tmp_path / "out")
    main(["x", "--tasks", f"--db={p}", "--name=Xuran", f"--export={out}"])
    assert [f for f in os.listdir(out)][0].startswith("Xuran_You_7_")
