"""开通 / 关闭多人派送: command, confirm card, access (same key as 添加岗位), write, verify, 撤回."""
from types import SimpleNamespace as NS

from app.config import Config, FeatureCfg
from app.core.audit import Audit
from app.core.outcome import Ctx
from app.router import MULTI, route
from tests.helpers import FakeDms, FakeLark
from app.bot import StaffOpsBot


def bot(tmp_path, fake):
    lark = FakeLark()
    cfg = Config(fleet=FeatureCfg(True, False, ["oc_1"], []), bot_allowed_open_ids=["ou_1"])
    return StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "a.db")), lark), lark

CTX = Ctx("ou_1", "oc_1", "om_1")


def click(value, who="ou_1", chat="oc_1", card="cardM"):
    return NS(event=NS(action=NS(value=value), operator=NS(open_id=who),
                       context=NS(open_chat_id=chat, open_message_id=card)))


def test_router_reads_on_off_in_chinese_and_english_and_ignores_a_bare_mention():
    for text, to in (("开通多人派送 7725550001", "1"), ("开启多人派送 772-555-0001", "1"), ("关闭多人派送 7725550001", "0"),
                     ("取消多人派送 7725550001", "0"), ("enable multi delivery 7725550001", "1"), ("disable multi-delivery 7725550001", "0")):
        r = route(text)
        assert r.feature == MULTI and r.phone == "7725550001" and r.status == to, text
    assert route("多人派送 7725550001") is None                      # no verb: not our business
    assert route("开通多人派送 7725550001 dry").dry


def test_confirm_card_then_write_then_verified_and_undo_puts_the_switch_back(tmp_path):
    fake = FakeDms()
    b, lark = bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 开通多人派送 7725550001")
    (_k, card), = lark.sent
    t = card["elements"][0]["text"]["content"]
    assert card["header"]["title"]["content"] == "开通多人派送" and "未开通 → 开通" in t and fake.updates == []
    confirm = card["elements"][1]["actions"][0]["value"]
    assert confirm["act"] == "multi" and "处理中" in b.on_card(click(confirm)).toast.content
    b._pool.shutdown(wait=True)
    assert len(fake.updates) == 1 and fake.updates[0]["isMultiDelivery"] == 1 and fake.updates[0]["status"] == "0"
    assert fake.detail["isMultiDelivery"] == 1
    # the snapshot lets 撤回 restore the switch (and nothing else)
    from app.features.undo import UndoService
    b.fleet.dms.list_groups = lambda: []
    b.fleet.dms.group_posts = lambda gid: []
    u = UndoService(b.fleet.dms, b.audit, b.undo_store)
    entry = b.undo_store.latest_by("ou_1")
    assert entry and entry.feature == "multi_delivery" and entry.before["multi"] == 0
    out = u.execute(entry.user_id_str, entry.id, CTX)
    assert out.kind == "done" and fake.detail["isMultiDelivery"] == 0


def test_already_in_that_state_is_a_noop_and_off_card_is_orange(tmp_path):
    fake = FakeDms()
    fake.detail["isMultiDelivery"] = 1
    b, lark = bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 开通多人派送 7725550001")
    assert lark.sent == [] and "无需修改" in lark.replies[0]
    b._handle(CTX, "@_user_1 关闭多人派送 7725550001")
    assert lark.sent[-1][1]["header"]["template"] == "orange"


def test_not_found_left_and_several_numbers(tmp_path):
    b, lark = bot(tmp_path, FakeDms(records=0))
    b._handle(CTX, "@_user_1 开通多人派送 7725550001")
    assert "不存在（外部员工）" in lark.replies[-1]
    b, lark = bot(tmp_path, FakeDms(status="1"))
    b._handle(CTX, "@_user_1 开通多人派送 7725550001")
    assert "已离职" in lark.replies[-1] and lark.sent == []
    b._handle(CTX, "@_user_1 开通多人派送 7725550001 7725550002")
    assert "一次只能改一个号码" in lark.replies[-1]


def test_same_access_as_fleet_and_only_the_requester_may_press(tmp_path):
    fake = FakeDms()
    cfg = Config(fleet=FeatureCfg(True, False, ["oc_1"], []), bot_allowed_open_ids=["ou_1"])
    lark = FakeLark()
    b = StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "m.db")), lark)
    b._handle(CTX, "@_user_1 开通多人派送 7725550001")
    confirm = lark.sent[-1][1]["elements"][1]["actions"][0]["value"]
    assert b.on_card(click(confirm, who="ou_evil")).toast.type == "error"          # not the requester
    assert b.on_card(click(confirm, chat="oc_other")).toast.type == "error"        # chat not whitelisted for 岗位
    b2 = StaffOpsBot(Config(fleet=FeatureCfg(True, False, ["oc_1"], []), bot_allowed_open_ids=["ou_ok"]), fake.client(),
                     Audit(str(tmp_path / "n.db")), FakeLark())
    assert b2.on_card(click(confirm)).toast.type == "error"                        # ou_1 is not on the bot allow-list there
    assert fake.updates == []
    b3 = StaffOpsBot(Config(bot_allowed_open_ids=["ou_1"]), fake.client(), Audit(str(tmp_path / "o.db")), FakeLark())
    b3._handle(CTX, "@_user_1 开通多人派送 7725550001")                              # fleet switched off: no card, a reason
    assert b3.lark.sent == []


# ---------------------------------------------------------------- by employee number (工号)
DRIVER = {"userIdStr": "E7", "userNo": "496358", "phone": "3015237486", "status": "0"}


def test_router_reads_an_employee_number_instead_of_a_phone():
    r = route("开通多人派送 496358")
    assert r.feature == MULTI and r.phone is None and r.job == "496358" and r.status == "1"
    assert route("关闭多人派送 工号 496358").job == "496358"
    r = route("开通多人派送 496358 7725550001")                       # a phone wins over a number
    assert r.phone == "7725550001" and r.job == ""
    r = route("开通多人派送 496358 496359")                           # two people: carried in phones so the bot refuses
    assert len(r.phones) == 2 and r.job == ""


def test_switch_by_employee_number_confirms_then_writes_and_checks_the_phone_on_execute(tmp_path):
    fake = FakeDms(extra_external=[DRIVER])
    b, lark = bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 开通多人派送 496358")
    (_k, card), = lark.sent
    assert "496358" in str(card) and fake.updates == []
    value = next(a for e in card["elements"] if e.get("tag") == "action" for a in e["actions"]
                 if a["text"]["content"].startswith("确认"))["value"]
    assert value["phone"] == "3015237486"                              # the card carries the phone read from DMS
    b.on_card(click(value))
    b._pool.shutdown(wait=True)
    assert len(fake.updates) == 1 and fake.updates[0]["isMultiDelivery"] == 1


def test_employee_number_that_is_unknown_internal_or_left_is_refused(tmp_path):
    b, lark = bot(tmp_path, FakeDms(records=0))
    b._handle(CTX, "@_user_1 开通多人派送 496358")
    assert "员工ID 496358 不存在（外部员工）" in lark.replies[-1] and lark.sent == []
    b._handle(CTX, "@_user_1 开通多人派送 GL700509")
    assert "内部员工的工号" in lark.replies[-1] and lark.sent == []
    b, lark = bot(tmp_path, FakeDms(extra_external=[dict(DRIVER, status="1")]))
    b._handle(CTX, "@_user_1 开通多人派送 496358")
    assert "已离职" in lark.replies[-1] and lark.sent == []
    b._handle(CTX, "@_user_1 开通多人派送 496358 496359")
    assert "一次只能改一个号码" in lark.replies[-1]


# ---------------------------------------------------------------- several people, one per line
D1 = {"userIdStr": "E7", "userNo": "496358", "phone": "3015237486", "status": "0"}
D2 = {"userIdStr": "E8", "userNo": "496359", "phone": "3015237487", "status": "0"}


def _confirm_value(card):
    return next(a for e in card["elements"] if e.get("tag") == "action" for a in e["actions"]
                if a["text"]["content"].startswith("确认"))["value"]


def test_router_reads_one_person_per_line_as_a_batch():
    r = route("开通多人派送\n7725550001\n496359")
    assert r.feature == MULTI and r.status == "1" and r.targets == (("7725550001", ""), ("496359", "496359"))
    assert route("关闭多人派送\n7725550001\n7725550001").targets == ()                 # the same person twice is one
    assert route("开通多人派送 7725550001").targets == ()                              # a single person is the old path


def test_batch_one_card_lists_everyone_then_one_click_changes_each_and_reports(tmp_path):
    fake = FakeDms(extra_external=[D1, D2])
    b, lark = bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 开通多人派送\n3015237486\n496359")
    (_k, card), = lark.sent
    t = card["elements"][0]["text"]["content"]
    assert "共 2 人" in t and "496358" in t and "496359" in t and fake.updates == []
    value = _confirm_value(card)
    assert value["act"] == "multi_batch" and len(value["items"]) == 2
    assert "处理中" in b.on_card(click(value)).toast.content
    b._pool.shutdown(wait=True)
    assert [u["isMultiDelivery"] for u in fake.updates] == [1, 1]
    done = lark.sent[-1][1]["text"] if lark.sent[-1][0] == "text" else str(lark.sent[-1][1])
    assert "成功 2 人" in done and "撤回" in done
    again = b.on_card(click(value))                                                      # a second click does nothing
    assert "已处理过" in again.toast.content and len(fake.updates) == 2


def test_batch_skips_the_ones_that_cannot_be_changed_and_says_why(tmp_path):
    fake = FakeDms(extra_external=[D1, dict(D2, status="1")])                            # the second one has left
    b, lark = bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 开通多人派送\n496358\n496359\nGL700509")
    (_k, card), = lark.sent
    t = card["elements"][0]["text"]["content"]
    assert "共 1 人" in t and "不会处理的" in t and "496359：" in t and "已离职" in t and "GL700509：" in t
    b.on_card(click(_confirm_value(card)))
    b._pool.shutdown(wait=True)
    assert len(fake.updates) == 1


def test_batch_with_nobody_valid_or_too_many_is_refused(tmp_path):
    b, lark = bot(tmp_path, FakeDms(records=0))
    b._handle(CTX, "@_user_1 开通多人派送\n496358\n496359")
    assert "没有可以修改的人" in lark.replies[-1] and lark.sent == []
    b._handle(Ctx("ou_1", "oc_1", "om_2"), "@_user_1 开通多人派送\n" + "\n".join(str(500000 + i) for i in range(21)))
    assert "一次最多改 20 个人" in lark.replies[-1]


def test_batch_card_only_the_requester_can_press_and_dms_trouble_stops_the_rest(tmp_path):
    fake = FakeDms(extra_external=[D1, D2])
    b, lark = bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 开通多人派送\n496358\n496359")
    (_k, card), = lark.sent
    assert "只有发起人" in b.on_card(click(_confirm_value(card), who="ou_9")).toast.content
    from app.core.outcome import ESCALATE, Outcome
    calls = []
    b.multi.execute = lambda uid, phone, to, dry, ctx: (calls.append(uid) or Outcome(ESCALATE, "DMS 调用失败，已转人工处理。", "boom"))
    out = b.multi.execute_batch([("E7", "3015237486"), ("E8", "3015237487")], "1", False, CTX)
    assert calls == ["E7"] and out.kind == ESCALATE and "未处理 1 人" in out.text
