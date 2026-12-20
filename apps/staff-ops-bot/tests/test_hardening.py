"""Pre-rollout hardening: stale-token refresh, file modes, undo (dry-run / backups), change-phone re-read, query masking."""
import os
import sqlite3
import stat
import threading

import httpx

from app.config import Config, FeatureCfg
from app.core.audit import Audit
from app.core.dms import DmsClient, LoginTokenProvider, StaticTokenProvider
from app.core.outcome import DENIED, DONE, DRY, INVALID, Ctx
from app.core.security import restrict_file_mode
from app.bot import StaffOpsBot
from app.features.undo import UndoService
from tests.helpers import FakeDms
from tests.test_change_phone import CTX, make
from tests.test_fleet_add import CTX as FCTX
from tests.test_query import FakeLark, FakeQueryDms
from tests.test_undo import add, rig


# ---------------------------------------------------------------- token refresh
def test_a_token_refreshed_by_another_thread_is_reused_not_logged_in_again():
    logins = []
    p = LoginTokenProvider("u", "p", login=lambda *a: logins.append(1) or f"tok{len(logins)}")
    used = p.get()                                    # tok1
    assert p.refresh(used) == "tok2"                  # first thread to hit the 401 logs in
    assert p.refresh(used) == "tok2"                  # second thread, same stale token: no second login
    assert len(logins) == 2
    assert p.refresh() == "tok3"                      # no stale hint = forced login, as before


def test_static_token_with_fallback_logs_in_once_for_concurrent_refreshes():
    logins = []
    fallback = LoginTokenProvider("u", "p", login=lambda *a: logins.append(1) or f"new{len(logins)}")
    sp = StaticTokenProvider("old", fallback=fallback)
    out = []
    ts = [threading.Thread(target=lambda: out.append(sp.refresh("old"))) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert set(out) == {"new1"} and len(logins) == 1


def test_dms_client_passes_the_token_it_used_when_a_401_comes_back():
    seen = []

    class Tokens:
        def __init__(self): self.t = "old"
        def get(self): return self.t
        def refresh(self, stale=""):
            seen.append(stale)
            self.t = "new"
            return self.t

    def handler(req):
        if req.headers["authorization"] == "Bearer old":
            return httpx.Response(401, json={})
        return httpx.Response(200, json={"code": 200, "data": {"ok": 1}})

    c = DmsClient("https://x", "tag", Tokens(), transport=httpx.MockTransport(handler))
    assert c._call("POST", "/a/b", json={})["data"] == {"ok": 1}
    assert seen == ["old"]


# ---------------------------------------------------------------- file modes
def test_restrict_file_mode_makes_the_db_and_its_wal_owner_only(tmp_path):
    f = tmp_path / "audit.db"
    for suffix in ("", "-wal", "-shm"):
        (tmp_path / f"audit.db{suffix}").write_text("x")
        os.chmod(tmp_path / f"audit.db{suffix}", 0o644)
    assert len(restrict_file_mode(str(f))) == 3
    assert all(stat.S_IMODE(os.stat(tmp_path / f"audit.db{s}").st_mode) == 0o600 for s in ("", "-wal", "-shm"))
    assert restrict_file_mode(str(f)) == []                         # nothing left to change
    assert restrict_file_mode(str(tmp_path / "missing.db")) == []   # a missing file is not an error


# ---------------------------------------------------------------- undo
def test_undo_in_dry_run_writes_nothing(tmp_path):
    fake, fleet, status, undo, store = rig(tmp_path)
    add(fleet, 115)
    before = [dict(g) for g in fake.vos]
    dry = UndoService(undo.dms, undo.audit, store, dry_run=True)
    out = dry.execute("E1", store.steps("E1", 1)[0].id, FCTX)
    assert out.kind == DRY and fake.vos == before and len(store.steps("E1", 5)) == 1   # nothing written, step still undoable


def test_status_steps_follow_the_status_dry_run_switch(tmp_path):
    fake, fleet, status, undo, store = rig(tmp_path)
    assert status.execute("E1", "7725550001", "1", False, FCTX).kind == DONE
    live_fleet_dry_status = UndoService(undo.dms, undo.audit, store, dry_run=False, dry_features={"status": True})
    assert live_fleet_dry_status.execute("E1", store.steps("E1", 1)[0].id, FCTX).kind == DRY
    assert fake.status == "1"



# ---------------------------------------------------------------- change phone
def test_change_phone_confirm_rebuilds_from_the_current_record_not_the_stored_one(tmp_path):
    fake = FakeDms()
    svc = make(tmp_path, fake)
    svc.start("7725550001", "3015237486", CTX)
    fake.detail["userName"] = "Edited Name"                           # someone edits the record in DMS meanwhile
    assert svc.confirm("1481", CTX).kind == DONE
    assert fake.phone_updates[0]["userName"] == "Edited Name"         # the write carries the current record


def test_change_phone_confirm_refuses_when_the_person_left_in_between(tmp_path):
    fake = FakeDms()
    svc = make(tmp_path, fake)
    svc.start("7725550001", "3015237486", CTX)
    fake.detail["status"] = "1"                                       # 离职 done in the meantime
    out = svc.confirm("1481", CTX)
    assert out.kind == DENIED and fake.phone_updates == []
    assert svc.confirm("1481", CTX).kind == INVALID                   # pending dropped: start again


def test_change_phone_confirm_refuses_when_the_phone_changed_in_between(tmp_path):
    fake = FakeDms()
    svc = make(tmp_path, fake)
    svc.start("7725550001", "3015237486", CTX)
    fake.detail["phoneNumber"] = "7725551111"
    out = svc.confirm("1481", CTX)
    assert out.kind == INVALID and "被改动过" in out.text and fake.phone_updates == []


# ---------------------------------------------------------------- query masking (opt-in)
def _qbot(tmp_path, mask, admin=()):
    cfg = Config(query=FeatureCfg(True, True, ["oc_1"], []), bot_allowed_open_ids=list(admin), query_mask_open_users=mask)
    lark = FakeLark()
    return StaffOpsBot(cfg, FakeQueryDms().client(), Audit(str(tmp_path / "q.db")), lark), lark


def _text(lark):
    (_, card), = [c for c in lark.sent if c[0] == "interactive"][:1]
    return "\n".join(e.get("text", {}).get("content", "") for e in card["elements"])


def test_query_cards_stay_unmasked_by_default(tmp_path):
    b, lark = _qbot(tmp_path, mask=False)
    b._handle(Ctx("ou_1", "oc_1", "om_1"), "@_user_1 查询 7725550002")
    assert "李小红" in _text(lark) and "7725550002" in _text(lark)


def test_query_masks_name_and_phone_when_the_asker_is_not_privileged(tmp_path):
    b, lark = _qbot(tmp_path, mask=True, admin=["ou_admin"])
    out, card = b.query.run("7725550002", Ctx("ou_1", "oc_1", "om_1"), full=False)
    t = "\n".join(e.get("text", {}).get("content", "") for e in card["elements"])
    assert "李小红" not in t and "7725550002" not in t and "772***0002" in t and "李*" in t
    out, card = b.query.run("7725550002", Ctx("ou_1", "oc_1", "om_1"), full=True)
    t = "\n".join(e.get("text", {}).get("content", "") for e in card["elements"])
    assert "李小红" in t and "7725550002" in t


def test_who_gets_the_full_card_when_masking_is_on(tmp_path):
    b, _ = _qbot(tmp_path, mask=True, admin=["ou_admin"])
    assert b._query_full("ou_admin") is True and b._query_full("ou_1") is False
    off, _ = _qbot(tmp_path, mask=False)
    assert off._query_full("ou_1") is True                            # default: nothing changes


# ---------------------------------------------------------------- external staff by 员工ID (HAR: selectUserId)
def test_external_staff_are_searched_by_employee_id_with_the_field_dms_uses():
    seen = []

    def handler(req):
        body = __import__("json").loads(req.content)
        seen.append(body)
        recs = [{"userIdStr": "Zm9v", "userNo": 512940, "userName": "*** Sophia", "phoneNumber": "120***2600",
                 "groupNames": "LDJ01,EWR-BRO", "postName": "Driver", "status": "0"},
                {"userIdStr": "YmFy", "userNo": 5129401, "userName": "*** Other", "phoneNumber": "120***0000",
                 "groupNames": "X", "postName": "Driver", "status": "0"}]       # a look-alike must not be returned
        return httpx.Response(200, json={"code": 200, "data": {"records": recs}})

    class T:
        def get(self): return "t"
        def refresh(self, stale=""): return "t"
    c = DmsClient("https://x", "tag", T(), transport=httpx.MockTransport(handler))
    found = c.search_external_by_user_no("512940")
    assert seen[0]["selectUserId"] == "512940" and seen[0]["userType"] == "01" and "userNo" not in seen[0]
    assert [s.user_no for s in found] == ["512940"]


# ---------------------------------------------------------------- 查<工号> glued to the command word
def test_employee_number_glued_to_the_command_word_is_still_an_employee_number():
    from app.router import QUERY, route
    for text, job in (("查700509", "700509"), ("@_user_1 查504205", "504205"), ("查询700509", "700509"),
                      ("谁700509", "700509"), ("查GL700509", "GL700509"), ("query700509", "700509"), ("查 700509", "700509")):
        r = route(text)
        assert r.feature == QUERY and r.job == job, text
    for text in ("查7725550001", "查1203202600", "查 779-703-4353"):         # phones are never cut into a 6-digit "number"
        assert route(text).job == "", text
    assert route("查\n700509\nGL504205").targets == (("700509", "700509"), ("504205", "GL504205"))


def test_employee_number_not_found_says_so_without_asking_to_check_a_phone(tmp_path):
    from app.features.query import QueryService
    svc = QueryService(FakeQueryDms().client(), Audit(str(tmp_path / "n.db")))
    out, card = svc.run("999999", Ctx("ou_1", "oc_1", "om_1"), "999999")
    assert card is None and out.text == "工号 999999 没查到（内部员工、外部员工里都没有）。"
    out, _ = svc.run("7725550009", Ctx("ou_1", "oc_1", "om_1"))              # a phone keeps its own wording
    assert "核对手机号" in out.text


# ---------------------------------------------------------------- wording and failure reasons in the chat
def test_external_cards_say_employee_id_and_internal_ones_keep_employee_number(tmp_path):
    from app.features.query import QueryService
    svc = QueryService(FakeQueryDms().client(), Audit(str(tmp_path / "w.db")))
    ext = "\n".join(e.get("text", {}).get("content", "") for e in svc.run("7725550001", Ctx("o", "c", "m"))[1]["elements"])
    internal = "\n".join(e.get("text", {}).get("content", "") for e in svc.run("7725550002", Ctx("o", "c", "m"))[1]["elements"])
    assert "员工ID**：" in ext and "工号**" not in ext
    assert "工号**：" in internal and "员工ID" not in internal


def test_a_failed_dms_call_shows_dms_own_answer_in_the_chat_and_still_notifies_the_owner(tmp_path):
    from app.core.outcome import ESCALATE, Outcome
    from tests.test_multi_delivery import bot
    b, lark = bot(tmp_path, FakeDms())
    out = Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", "DMS error code=500 msg=岗位不存在")
    b._deliver(out, Ctx("ou_1", "oc_1", "om_1"), None, phone="7725550001", what="换车队")
    assert lark.replies[-1] == "DMS 调用失败，已转人工处理。\n原因：DMS error code=500 msg=岗位不存在"
    assert len(lark.owner) == 1 and "岗位不存在" in lark.owner[0]


def test_only_a_dms_call_failure_gets_a_reason_other_escalations_keep_their_text(tmp_path):
    from app.core.outcome import ESCALATE, Outcome
    from app.bot import StaffOpsBot
    token = Outcome(ESCALATE, "DMS 登录已失效，已通知管理员，请稍后再试。", "token help: open the browser, press F12 ...")
    assert StaffOpsBot._public(token) == token.text                       # the token how-to never goes to the group
    long = Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", "x" * 500)
    assert len(StaffOpsBot._public(long)) < 260
    assert StaffOpsBot._public(Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", "")) == "DMS 调用失败，已转人工处理。"
