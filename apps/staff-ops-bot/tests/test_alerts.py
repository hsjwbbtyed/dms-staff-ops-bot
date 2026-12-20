"""Owner alerts: faults are merged per kind, no-result replies come as one digest per hour."""
from app.alerts import OwnerAlerts, mask_command
from app.core.outcome import Ctx
from tests.helpers import FakeDms
from tests.test_multi_delivery import bot

CTX = Ctx("ou_1", "oc_1", "om_1")


def rig(**kw):
    sent, now = [], [1000.0]
    return OwnerAlerts(sent.append, clock=lambda: now[0], **kw), sent, now


def test_the_same_fault_is_sent_once_then_merged_into_one_line():
    a, sent, now = rig(window_s=600)
    a.fault("⚠️ 需人工处理：DMS 调用失败\n功能：status 手机 7725550001")
    for ph in ("7725550002", "7725550003", "7725550004"):                  # other people, same outage: same kind
        now[0] += 60
        a.fault(f"⚠️ 需人工处理：DMS 调用失败\n功能：status 手机 {ph}")
    assert len(sent) == 1
    a.tick()
    assert len(sent) == 1                                                    # the window is still open
    now[0] += 600
    a.tick()
    assert len(sent) == 2 and "又出现 3 次" in sent[1]
    now[0] += 700
    a.tick()
    assert len(sent) == 2                                                    # nothing more to say


def test_a_different_fault_is_never_swallowed_by_another():
    a, sent, _ = rig()
    a.fault("⚠️ 需人工处理：DMS 调用失败\n功能：status")
    a.fault("⚠️ 机器人后台任务出错\n错误：KeyError")
    a.fault("⚠️ 需人工处理：DMS 调用失败\n功能：status")
    assert len(sent) == 2


def test_a_fault_after_the_window_is_sent_again_and_carries_the_merged_count():
    a, sent, now = rig(window_s=600)
    a.fault("⚠️ x\nfunc")
    a.fault("⚠️ x\nfunc")
    a.fault("⚠️ x\nfunc")
    now[0] += 601
    a.fault("⚠️ x\nfunc")                                                    # before any tick: still reported, with the count
    assert len(sent) == 2 and "还出现了 2 次" in sent[1]


def test_digest_is_one_message_per_hour_grouped_with_masked_samples():
    a, sent, now = rig(digest_s=3600)
    for cmd in ("@_user_1 查700509", "查504205", "@_user_1 查 504205"):
        a.note("notfound", "query", "工号 504205 没查到（内部员工、外部员工里都没有）。", cmd)
    a.note("invalid", "status", "没有识别到手机号", "离职 7725550001 me@gofo.com")
    now[0] += 3000
    a.tick()
    assert sent == []                                                        # not yet an hour
    now[0] += 700
    a.tick()
    assert len(sent) == 1
    t = sent[0]
    assert "共 4 条（2 类）" in t and "×3 [没查到] query" in t and "×1 [没看懂/格式不对] status" in t
    assert "772***0001" in t and "7725550001" not in t and "me***@gofo.com" in t and "504205" in t
    assert t.index("×3") < t.index("×1")                                    # the most frequent first
    now[0] += 4000
    a.tick()
    assert len(sent) == 1                                                    # an empty hour sends nothing


def test_digest_can_be_turned_off_and_is_bounded():
    a, sent, now = rig(digest_s=0)
    a.note("notfound", "query", "x", "查1")
    now[0] += 99999
    a.tick()
    assert sent == []
    for i in range(2500):
        a.note("notfound", "query", "x", f"查{i}")
    assert len(a._notes) == 2000


def test_mask_command_keeps_employee_numbers_and_hides_phones_and_mailboxes():
    assert mask_command("@_user_1 查 700509 7725550001 a.b@gofo.com") == "查 700509 772***0001 a.***@gofo.com"


# ---------------------------------------------------------------- wired into the bot
def test_bot_counts_not_found_replies_for_the_digest_and_sends_nothing_at_once(tmp_path):
    b, lark = bot(tmp_path, FakeDms(records=0))
    b._handle(CTX, "@_user_1 开通多人派送 7725550001")
    assert "不存在" in lark.replies[-1] and lark.owner == []                 # not an owner DM
    assert len(b.alerts._notes) == 1 and b.alerts._notes[0][0] == "notfound"
    now = [b.alerts._digest_at + 4000]
    b.alerts._clock = lambda: now[0]
    b.alerts.tick()
    assert len(lark.owner) == 1 and "没查到" in lark.owner[0] and "772***0001" in lark.owner[0]


def test_bot_merges_repeated_escalations_into_one_owner_dm(tmp_path):
    b, lark = bot(tmp_path, FakeDms())
    from app.core.outcome import ESCALATE, Outcome
    for i in range(3):
        b._deliver(Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", "boom"), Ctx("ou_1", "oc_1", f"om_{i}"), None, phone=f"772555000{i}", what="status")
    assert len(lark.owner) == 1


def test_a_background_task_that_raises_is_reported_not_lost(tmp_path):
    b, lark = bot(tmp_path, FakeDms())

    def boom():
        raise KeyError("form value missing")
    b._submit(b._pool, boom)
    b._pool.shutdown(wait=True)
    assert len(lark.owner) == 1 and "后台任务出错" in lark.owner[0] and "KeyError" in lark.owner[0]


def test_start_up_message_goes_to_the_owner_with_version_and_switches(tmp_path):
    b, lark = bot(tmp_path, FakeDms())
    b.version = "abc1234"
    b._announce_start()
    assert len(lark.owner) == 1
    t = lark.owner[0]
    assert "已启动" in t and "abc1234" in t and "岗位/车队/多人派送/撤回 开" in t and "重置密码 试运行" in t and "创建账号/外部员工 关" in t and "汇总" in t


def test_start_up_message_failure_never_stops_the_bot(tmp_path):
    b, lark = bot(tmp_path, FakeDms())
    b.lark.dm_owner = lambda text: (_ for _ in ()).throw(RuntimeError("feishu down"))
    b._announce_start()                                                       # must not raise


def test_digest_lists_every_entry_with_time_asker_and_chat():
    a, sent, now = rig(digest_s=3600, describe=lambda oid, cid: f"Sophia · 群{cid}")
    a.note("notfound", "fleet_add", "没有找到组织/车队「X」。", "add 7725550001 X dsp", ("ou_1", "oc_9"))
    a.note("notfound", "fleet_add", "没有找到组织/车队「X」。", "add 7725550002 X dsp", ("ou_2", "oc_8"))
    now[0] += 3700
    a.tick()
    text = sent[0]
    assert text.count("Sophia · 群oc_9") == 1 and "Sophia · 群oc_8" in text
    assert "add 772***0001 X dsp" in text and "add 772***0002 X dsp" in text


def test_digest_still_works_when_the_name_lookup_fails():
    def boom(oid, cid):
        raise RuntimeError("lark down")
    a, sent, now = rig(digest_s=3600, describe=boom)
    a.note("invalid", "status", "x", "离职", ("ou_1", "oc_1"))
    now[0] += 3700
    a.tick()
    assert "ou_1 · oc_1" in sent[0]


def test_daily_heartbeat_counts_the_audit_and_is_sent_once_a_day(tmp_path):
    b, lark = bot(tmp_path, FakeDms())
    object.__setattr__(b.cfg, "heartbeat_hour", 0)            # always past the hour
    b.audit.log(feature="status", event="attempt", requester="ou_1", chat_id="oc_1", message_id="m1", target_user_no="1")
    b.audit.log(feature="status", event="ok", requester="ou_1", chat_id="oc_1", message_id="m1", target_user_no="1")
    b.audit.log(feature="status", event="attempt", requester="ou_1", chat_id="oc_1", message_id="m2", target_user_no="2")
    b.alerts.note("notfound", "query", "x", "查1")
    b._heartbeat_if_due()
    b._heartbeat_if_due()                                     # same day: nothing more
    assert len(lark.owner) == 1
    text = lark.owner[0]
    assert "运行正常" in text and "写入成功 1" in text and "没有结果的回复 1 条" in text and "1 次写入开始了但没有结果记录" in text


def test_heartbeat_can_be_turned_off_and_a_restart_after_the_hour_does_not_resend(tmp_path):
    b, lark = bot(tmp_path, FakeDms())
    object.__setattr__(b.cfg, "heartbeat_hour", -1)
    b._heartbeat_if_due()
    assert lark.owner == []
    object.__setattr__(b.cfg, "heartbeat_hour", 0)
    b._arm_heartbeat()
    b._heartbeat_if_due()
    assert lark.owner == []
