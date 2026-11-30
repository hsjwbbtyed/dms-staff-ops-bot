import io
import logging
import sqlite3
from datetime import datetime

from app import oplog
from app.core.audit import Audit
from app.timeutil import UTC, fmt, stamps, utc_text_to_et


def at(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)


def test_winter_and_summer_conversions_follow_dst():
    w = stamps(at("2026-11-30 19:00:00"))
    assert w == {"utc": "2026-11-30 19:00:00", "et": "2026-11-30 14:00:00 EST",
                 "pt": "2026-11-30 11:00:00 PST", "bj": "2026-12-01 03:00:00 CST"}
    s = stamps(at("2026-07-01 12:00:00"))
    assert (s["et"], s["pt"], s["bj"]) == ("2026-07-01 08:00:00 EDT", "2026-07-01 05:00:00 PDT",
                                           "2026-07-01 20:00:00 CST")        # Beijing has no DST


def test_naive_datetime_is_read_as_utc():
    assert fmt(datetime(2026, 11, 30, 19, 0, 0)) == "2026-11-30 14:00:00 EST"
    assert utc_text_to_et("2026-11-30 19:00:00") == "2026-11-30 14:00:00 EST"


def test_audit_rows_carry_all_zones_for_the_same_instant(tmp_path):
    db = str(tmp_path / "a.db")
    Audit(db).log(feature="f", event="e", requester="ou_1", chat_id="oc_1")
    ts, et, pt, bj = sqlite3.connect(db).execute("select ts,ts_et,ts_pt,ts_bj from audit").fetchone()
    assert et == utc_text_to_et(ts) and et.endswith(("EST", "EDT")) and pt.endswith(("PST", "PDT")) and bj.endswith("CST")
    from app.timeutil import BJ, PT
    utc = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
    assert pt == fmt(utc, PT) and bj == fmt(utc, BJ)                        # all four are the same instant


def test_old_audit_db_is_upgraded_and_old_rows_show_eastern_time(tmp_path, capsys):
    db = str(tmp_path / "old.db")
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE audit (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, feature TEXT, event TEXT)")
    c.execute("INSERT INTO audit (ts,feature,event) VALUES ('2026-11-30 19:00:00','status','ok')")
    c.commit()
    c.close()
    oplog.main(["oplog", "5", db])
    assert capsys.readouterr().out.startswith("2026-11-30 14:00:00 EST |")      # converted, not shown as UTC
    oplog.main(["oplog", "5", db, "--all-zones"])
    assert "| - | - |" in capsys.readouterr().out                                # old row: no stored PT/BJ, shown as '-'


def test_log_lines_use_eastern_time():
    import main
    buf = io.StringIO()
    h = logging.StreamHandler(buf)
    h.setFormatter(main.EasternFormatter("%(asctime)s %(message)s"))
    rec = logging.LogRecord("x", logging.INFO, __file__, 1, "hello", None, None)
    rec.created = at("2026-11-30 19:00:00").timestamp()
    h.emit(rec)
    assert buf.getvalue().strip() == "2026-11-30 14:00:00 EST hello"
