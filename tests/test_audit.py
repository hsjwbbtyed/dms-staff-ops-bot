import sqlite3

from app.core.audit import Audit


def rows(path):
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    return [dict(r) for r in c.execute("select * from audit order by rowid")]


def test_operation_log_records_who_where_when(tmp_path):
    a = Audit(str(tmp_path / "a.db"))
    a.identify = lambda oid, cid: {"name": "Sophia", "employee_no": "GL1", "chat_name": "Ops group"}
    a.log(feature="reset_pwd", event="attempt", requester="ou_1", chat_id="oc_1", phone="7725550001",
          email="a@gofo.com")
    r = rows(str(tmp_path / "a.db"))[0]
    assert (r["requester_open_id"], r["requester_name"], r["requester_employee_no"]) == ("ou_1", "Sophia", "GL1")
    assert (r["chat_id"], r["chat_name"]) == ("oc_1", "Ops group")
    assert r["ts"] and r["email_masked"] == "a***@gofo.com"        # time recorded, mailbox still masked


def test_failed_identity_lookup_never_blocks_the_audit_write(tmp_path):
    a = Audit(str(tmp_path / "a.db"))

    def boom(oid, cid):
        raise RuntimeError("lark down")
    a.identify = boom
    a.log(feature="reset_pwd", event="search", requester="ou_1", chat_id="oc_1")
    r = rows(str(tmp_path / "a.db"))[0]
    assert r["requester_open_id"] == "ou_1" and r["requester_name"] == ""
