import sqlite3

from app.core.audit import Audit
from app.core.dms import build_update_payload
from app.core.security import RateLimiter, check_access, email_allowed, validate_phone
from app.config import FeatureCfg
from tests.helpers import DETAIL


def test_validate_phone():
    assert validate_phone("7725550001") == ("7725550001", "")
    assert validate_phone("17725550001") == ("7725550001", "")
    assert validate_phone("772555001")[0] is None and "9 位" in validate_phone("772555001")[1]
    assert validate_phone("77255500011")[0] is None
    assert validate_phone("0725550001")[0] is None


def test_update_payload_matches_frontend_shape():
    p = build_update_payload(DETAIL, "1")
    assert p["status"] == "1" and p["userType"] == "01" and p["openLogin"] == 0
    assert p["baseUserGroupsDTOList"] == [{"groupId": 83, "postList": [115]}, {"groupId": 1420, "postList": [115]}]
    assert "baseUserGroupsInfoVOS" not in p and len(p) == 21


def test_access_is_per_feature():
    assert "chat_id" in check_access(FeatureCfg(), "oc_1", "ou_1")
    f = FeatureCfg(allowed_chat_ids=["oc_1"], allowed_open_ids=["ou_1"])
    assert check_access(f, "oc_1", "ou_1") is None
    assert check_access(f, "oc_2", "ou_1") and check_access(f, "oc_1", "ou_2")


def test_rate_limiter_and_email_domain():
    rl = RateLimiter(2, 60)
    assert rl.allow("u", 0) and rl.allow("u", 1) and not rl.allow("u", 2) and rl.allow("u", 62)
    assert email_allowed(["gofo.com"], "a@GOFO.com") and not email_allowed(["gofo.com"], "a@x.com")
    assert email_allowed([], "a@x.com")


def test_audit_upgrades_old_db(tmp_path):
    path = str(tmp_path / "old.db")
    c = sqlite3.connect(path)       # schema of the old reset-only bot
    c.execute("CREATE TABLE audit (ts TEXT, requester_open_id TEXT, chat_id TEXT, email_masked TEXT, "
              "phone_masked TEXT, target_user_no TEXT, event TEXT, detail TEXT)")
    c.execute("INSERT INTO audit VALUES ('t','ou','oc','','','1','reset_ok','')")
    c.commit(); c.close()
    a = Audit(path)
    a.log(feature="status", event="ok", requester="ou", chat_id="oc", phone="7725550001")
    rows = sqlite3.connect(path).execute("select event, feature from audit order by rowid").fetchall()
    assert rows == [("reset_ok", None), ("ok", "status")]
