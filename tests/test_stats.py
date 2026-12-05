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
