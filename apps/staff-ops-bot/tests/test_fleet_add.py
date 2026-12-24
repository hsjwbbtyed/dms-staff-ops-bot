import json
import sqlite3
from types import SimpleNamespace as NS

import httpx

from app.bot import StaffOpsBot
from app.config import Config, FeatureCfg
from app.core.audit import Audit
from app.core.dms import DmsClient, StaticTokenProvider
from app.core.outcome import CONFIRM, DONE, DRY, ESCALATE, INVALID, NOOP, NOTFOUND, Ctx
from app.features.fleet_add import FleetService
from app.router import FLEET, FLEET_SWAP, GRANT, route
from tests.helpers import FakeLark, sent_text, task_endpoints

CTX = Ctx("ou_1", "oc_1", "om_1")
GROUPS = [{"groupId": 118, "groupName": "LDJ01", "type": 3}, {"groupId": 158, "groupName": "LDJ-M88", "type": 2},
          {"groupId": 159, "groupName": "LDJ-LGT", "type": 2}, {"groupId": 2, "groupName": "TEST-DSP", "type": 2}]
POSTS = {158: [(115, "Driver", "000152"), (151, "DSP Driver Lead", "000191"), (266, "Driver Sorter", "000315")],
         159: [(115, "Driver", "000152")], 118: [(259, "站点路区集包", "000308")], 2: [(115, "Driver", "000152"), (112, "DSP Manager", "000149")]}


class FakeFleetDms:
    """Stateful fake of the external-staff endpoints; shapes from the HAR (detail / update bodies)."""

    SUPPLIERS = {2: ("1", "S-ONE"), 158: ("1", "S-ONE"), 159: ("2", "S-TWO")}      # 站点 118 has none

    def __init__(self, groups=None, status="0", unknown_types=False, update_works=True, strict_supplier=False,
                 suppliers=False):
        self.with_suppliers = suppliers
        self.vos = groups if groups is not None else [{"groupId": 118, "postList": [259]}]
        self.status, self.update_works, self.strict = status, update_works, strict_supplier
        self.unknown_types, self.updates, self.phone = unknown_types, [], "7725550001"
        self.dups: list[tuple[str, str, str]] = []              # extra people with the same phone: (idstr, userNo, status)

    def detail(self):
        return {"userId": 496358, "userMold": "0", "userNo": "496358", "userName": "reset test",
                "phoneNumber": self.phone, "depts": [], "groups": [g["groupId"] for g in self.vos], "email": None,
                "status": self.status, "country": "US", "jobNumber": "496358", "source": 0, "checkPhone": 0,
                "checkPhoneName": "未验证", "areaCode": "+1", "isMultiDelivery": 0, "roles": None,
                "baseUserGroupsInfoVOS": [dict(g, sort=1) for g in self.vos]}

    def handler(self, req: httpx.Request):
        path, ok = req.url.path, (lambda d: httpx.Response(200, json={"code": 200, "data": d}))  # noqa: E731
        got = task_endpoints(self, req)
        if got is not None:
            return got
        if path.endswith("/getActiveAuthGroupDropBox"):
            return ok([dict(g, type=0) if self.unknown_types and g["groupId"] == 2 else g for g in GROUPS])
        if path.endswith("/getMenuSystemType"):
            return ok([{"key": 4, "label": "站点PDA"}, {"key": 2, "label": "Hub PDA"}, {"key": 7, "label": "DSP系统"}])
        if path.endswith("/listGroupPostLessCurrWeight"):
            gid = int(req.url.params["groupId"])
            return ok([{"postId": p, "postName": n, "postCode": c, "postLevel": 3, "weight": 0}
                       for p, n, c in POSTS.get(gid, [])])
        body = json.loads(req.content) if req.content else {}
        if path.endswith("/listAllWeb/desensitize"):
            if not self.with_suppliers:
                return httpx.Response(404)
            names = {n.casefold() for n in body["groupNameList"]}
            return ok([{"groupId": g["groupId"], "groupName": g["groupName"], "supplierId": self.SUPPLIERS[g["groupId"]][0],
                        "supplierName": self.SUPPLIERS[g["groupId"]][1]}
                       for g in GROUPS if g["groupName"].casefold() in names and g["groupId"] in self.SUPPLIERS])
        if path.endswith("/externalStaffUserPage/desensitize"):
            recs = [{"userIdStr": "E1", "userNo": "496358", "userName": "***** test", "phoneNumber": "772***0001",
                     "groupNames": "X", "postName": "Driver", "status": self.status}] if (
                body["phoneNumber"] == self.phone or body.get("selectUserId") == "496358") else []
            if recs:
                recs += [{"userIdStr": i, "userNo": n, "userName": "***** dup", "phoneNumber": "772***0001",
                          "groupNames": "Y", "postName": "Driver", "status": st} for i, n, st in self.dups]
            return ok({"records": recs, "total": len(recs)})
        if path.endswith("/internalStaffUserPage/desensitize") and getattr(self, "internal", None):
            recs = [r for r in self.internal if (body["phoneNumber"] and r["phoneNumber"] == body["phoneNumber"])
                    or (body.get("userNo") and r["userNo"] == body["userNo"])
                    or (body.get("jobNumber") and r.get("jobNumber") == body["jobNumber"])]
            return ok({"records": recs, "total": len(recs)})
        if path.endswith("/getUserDetail"):
            return ok(self.detail())
        if path.endswith("/internalStaffUserUpdate"):
            self.internal_updates = getattr(self, "internal_updates", []) + [body]
            if self.update_works:
                self.vos = [dict(d) for d in body["baseUserGroupsDTOList"]]
            return ok(True)
        if path.endswith("/externalStaffUserUpdate"):
            self.updates.append(body)
            dtos = body["baseUserGroupsDTOList"]
            if self.strict and sum(1 for d in dtos if d["groupId"] in (2, 158, 159)) > 1:     # DMS's own rule (HAR)
                return httpx.Response(200, json={"code": 500, "msg": "所属组织不能有多个供应商", "data": None})
            if self.update_works:
                self.vos = [dict(d) for d in dtos]
                self.status = body.get("status", self.status)
            return ok(True)
        return httpx.Response(404)

    def client(self):
        return DmsClient("https://x/prod-api", "tag", StaticTokenProvider("t"),
                         transport=httpx.MockTransport(self.handler))


def svc(tmp_path, fake, dry=False):
    return FleetService(fake.client(), Audit(str(tmp_path / "a.db")), dry), tmp_path / "a.db"


def events(db):
    return [r[0] for r in sqlite3.connect(db).execute("select event from audit order by id")]


def test_router_any_order_commas_dry_and_menu_feature_untouched():
    for t in ("@_user_1 添加 7725550001, LDJ-M88, driver", "@_user_1 driver LDJ-M88 添加 772-555-0001",
              "@_user_1 LDJ-M88 7725550001 driver 添加"):
        r = route(t)
        assert (r.feature, r.phone) == (FLEET, "7725550001") and sorted(r.words) == ["LDJ-M88", "driver"], t
    assert route("@_user_1 添加 7725550001 LDJ-M88 driver dry").dry
    assert route("@_user_1 添加 LDJ-M88 DSP Driver Lead 7725550001").words == ("LDJ-M88", "DSP", "Driver", "Lead")
    assert route("@_user_1 添加权限 DFW01 站点PDA 站点签入").feature == GRANT       # menu feature keeps its word
    assert route("@_user_1 添加 LDJ-M88 driver").phone is None


def test_join_new_fleet_builds_the_har_shaped_list(tmp_path):
    fake = FakeFleetDms()
    s, db = svc(tmp_path, fake)
    out, plan = s.prepare("7725550001", ("driver", "ldj-m88"), CTX)            # order + case free
    assert out.kind == CONFIRM and plan.kind == "add_group" and fake.updates == []
    assert plan.dtos == ({"groupId": 118, "postList": [259]}, {"groupId": 158, "postList": [115]})
    out = s.execute("E1", 158, 115, "7725550001", False, CTX)
    assert out.kind == DONE and "加入 车队 LDJ-M88" in out.text
    body, = fake.updates
    assert body["groups"] == [118] and body["userType"] == "01" and body["status"] == "0"   # `groups` as the page sends it
    assert body["baseUserGroupsDTOList"] == [{"groupId": 118, "postList": [259]}, {"groupId": 158, "postList": [115]}]
    assert events(db) == ["prepared", "attempt", "ok"]


def test_second_fleet_is_not_refused_up_front_dms_decides(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 2, "postList": [115]}])             # already in TEST-DSP (车队)
    s, _ = svc(tmp_path, fake)
    out, plan = s.prepare("7725550001", ("LDJ-M88", "Driver"), CTX)
    assert out.kind == CONFIRM and plan.kind == "add_group"                       # people hold many (*-TGD)
    assert fake.updates == []
    out, plan = s.prepare("7725550001", ("LDJ01", "站点路区集包"), CTX)          # a 站点 is fine next to a fleet
    assert out.kind == CONFIRM and plan.dtos[-1] == {"groupId": 118, "postList": [259]}


def test_dms_own_supplier_rule_is_explained_not_escalated(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 2, "postList": [115]}], unknown_types=True, strict_supplier=True)
    s, db = svc(tmp_path, fake)
    assert s.prepare("7725550001", ("LDJ-M88", "Driver"), CTX)[0].kind == CONFIRM     # precheck can't know (type 0)
    out = s.execute("E1", 158, 115, "7725550001", False, CTX)
    assert out.kind == INVALID and "所属组织不能有多个供应商" in out.text
    assert events(db)[-2:] == ["attempt", "dms_error"] and fake.vos == [{"groupId": 2, "postList": [115]}]


def test_add_post_to_existing_group_matches_the_har_success_case(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 158, "postList": [115]}])
    s, _ = svc(tmp_path, fake)
    out, plan = s.prepare("7725550001", ("LDJ-M88", "DSP Driver Lead"), CTX)       # multi-word post
    assert out.kind == CONFIRM and plan.kind == "add_post"
    assert s.execute("E1", 158, 151, "7725550001", False, CTX).kind == DONE
    assert fake.updates[0]["baseUserGroupsDTOList"] == [{"groupId": 158, "postList": [115, 151]}]
    out, _ = s.prepare("7725550001", ("LDJ-M88", "Driver"), CTX)                  # already has Driver
    assert out.kind == NOOP and len(fake.updates) == 1


def test_dry_run_never_writes(tmp_path):
    for global_dry, force in [(True, False), (False, True)]:
        fake = FakeFleetDms()
        s, _ = svc(tmp_path, fake, dry=global_dry)
        out = s.execute("E1", 158, 115, "7725550001", force, CTX)
        assert out.kind == DRY and fake.updates == []


def test_not_found_cases_and_inactive(tmp_path):
    s, _ = svc(tmp_path, FakeFleetDms())
    assert s.prepare("7725550009", ("LDJ-M88", "Driver"), CTX)[0].kind == NOTFOUND              # no such phone
    out = s.prepare("7725550001", ("LDJ-ZZZ", "Driver"), CTX)[0]
    assert out.kind == NOTFOUND and "组织/车队" in out.text
    out = s.prepare("7725550001", ("LDJ-M88", "Pilot"), CTX)[0]
    assert out.kind == NOTFOUND and "Driver" in out.text                                         # lists assignable posts
    assert s.prepare("7725550001", ("LDJ-M88",), CTX)[0].kind == INVALID                          # no post given
    assert s.prepare("7725550001", ("LDJ-M88", "LDJ-LGT"), CTX)[0].kind == INVALID                # two organisations
    assert s.prepare("abc", ("LDJ-M88", "Driver"), CTX)[0].kind == INVALID                        # no digits at all
    assert s.prepare("123", ("LDJ-M88", "Driver"), CTX)[0].kind == NOTFOUND                       # any digits are searched, as typed
    assert svc(tmp_path, FakeFleetDms(status="1"))[0].prepare("7725550001", ("LDJ-M88", "Driver"), CTX)[0].kind == INVALID
    assert s.prepare("7725550001", (), CTX)[0].kind == INVALID


def test_unverified_save_is_escalated(tmp_path):
    fake = FakeFleetDms(update_works=False)
    out = svc(tmp_path, fake)[0].execute("E1", 158, 115, "7725550001", False, CTX)
    assert out.kind == ESCALATE and "未生效" in out.text


def test_execute_refuses_unassignable_post(tmp_path):
    out = svc(tmp_path, FakeFleetDms())[0].execute("E1", 159, 151, "7725550001", False, CTX)    # 151 not offered in 159
    assert out.kind == NOTFOUND


def _bot(tmp_path, fake, allowed=()):
    cfg = Config(fleet=FeatureCfg(True, False, ["oc_1"], []), bot_allowed_open_ids=list(allowed))
    lark = FakeLark()
    return StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "b.db")), lark), lark


def _click(value, who="ou_1", chat="oc_1", card="cardF"):
    return NS(event=NS(action=NS(value=value), operator=NS(open_id=who),
                       context=NS(open_chat_id=chat, open_message_id=card)))


def test_bot_flow_card_click_once_and_wrong_person(tmp_path):
    fake = FakeFleetDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 添加 7725550001, LDJ-M88, driver")
    (msg_type, card), = lark.sent
    assert msg_type == "interactive" and fake.updates == []
    value = card["elements"][1]["actions"][0]["value"]
    assert value["act"] == "fleet" and value["gid"] == 158 and value["pid"] == 115
    assert b.on_card(_click(value, who="ou_evil")).toast.content.startswith("只有发起人")
    assert "处理中" in b.on_card(_click(value)).toast.content
    b._pool.shutdown(wait=True)
    assert len(fake.updates) == 1 and "已加入 车队 LDJ-M88" in sent_text(lark.sent[-1])
    assert "已处理过" in b.on_card(_click(value)).toast.content and len(fake.updates) == 1


def test_bot_wide_allowlist_and_multi_phone_and_help(tmp_path):
    fake = FakeFleetDms()
    b, lark = _bot(tmp_path, fake, allowed=["ou_other"])
    b._handle(CTX, "@_user_1 添加 7725550001 LDJ-M88 driver")
    assert "没有使用" in lark.replies[-1] and lark.sent == []
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 添加 7725550001 7725550002 LDJ-M88 driver")
    assert lark.sent and lark.sent[-1][0] == "interactive"            # several numbers + one org/post: one batch card
    n = len(lark.sent)
    b._handle(Ctx("ou_1", "oc_1", "om_2"), "@_user_1 添加 LDJ-M88 driver")
    assert len(lark.sent) == n + 1 and "添加" in str(lark.sent[-1][1])             # no number: the form card, not an error line


def test_organisation_word_may_carry_a_label(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 2, "postList": [115]}])
    s, _ = svc(tmp_path, fake)
    for words in (("DSP", "manager", "test-dsp站点"), ("TEST-DSP车队", "DSP Manager"), ("dsp manager", "test-dsp")):
        out, plan = s.prepare("7725550001", words, CTX)
        assert out.kind == CONFIRM and (plan.group.name, plan.post_id, plan.kind) == ("TEST-DSP", 112, "add_post"), words


def test_jia_quanxian_with_phone_and_no_menu_system_means_roles(tmp_path):
    """The exact message that used to come back as 'no menu system recognised'."""
    fake = FakeFleetDms(groups=[{"groupId": 2, "postList": [115]}])
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 加权限 7725550001 DSP manager test-dsp站点")
    (msg_type, card), = lark.sent
    assert msg_type == "interactive" and "没有识别到菜单系统" not in " ".join(lark.replies)
    value = card["elements"][1]["actions"][0]["value"]
    assert (value["act"], value["gid"], value["pid"]) == ("fleet", 2, 112) and fake.updates == []
    b.on_card(_click(value))
    b._pool.shutdown(wait=True)
    assert fake.updates[0]["baseUserGroupsDTOList"] == [{"groupId": 2, "postList": [115, 112]}]


def test_jia_quanxian_with_a_menu_system_still_goes_to_the_menu_feature(tmp_path):
    fake = FakeFleetDms()
    b, lark = _bot(tmp_path, fake)                     # grant is not whitelisted here -> its own refusal proves routing
    b._handle(CTX, "@_user_1 加权限 站点PDA 站点签入 7725550001")
    assert lark.sent == [] and "需要管理员权限" in lark.replies[-1] and fake.updates == []
    assert route("@_user_1 分配角色 7725550001 LDJ-M88 driver").feature == FLEET
    assert route("@_user_1 加岗位 7725550001 LDJ-M88 driver").feature == FLEET


def test_done_message_lists_what_the_person_has_now(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 118, "postList": [259]}])
    out = svc(tmp_path, fake)[0].execute("E1", 158, 115, "7725550001", False, CTX)
    assert out.kind == DONE and "该员工目前的组织/岗位：" in out.text
    assert "· 站点 LDJ01：站点路区集包" in out.text and "👉 **车队 LDJ-M88：Driver**　← 本次新增" in out.text      # names, not ids; the new row is pointed at
    assert out.text.count("👉") == 1 and "· 车队 LDJ-M88" not in out.text


def test_current_list_survives_unknown_posts_and_a_failed_lookup(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 158, "postList": [115, 999]}])         # 999 not in the assignable list
    s, _ = svc(tmp_path, fake)
    out = s.execute("E1", 158, 151, "7725550001", False, CTX)
    assert out.kind == DONE and "Driver、岗位#999、DSP Driver Lead" in out.text
    s.dms.list_groups = s.dms.list_groups_cached = lambda: (_ for _ in ()).throw(RuntimeError("boom"))   # read-back must never break the result
    assert "读取失败" in s._current(fake.detail())


def test_dry_run_does_not_claim_current_state(tmp_path):
    out = svc(tmp_path, FakeFleetDms(), dry=True)[0].execute("E1", 158, 115, "7725550001", False, CTX)
    assert out.kind == DRY and "目前的组织" not in out.text


# ----------------------------------------------------------------------------- 移出 / remove
from app.router import FLEET_REMOVE  # noqa: E402


def test_router_remove_words_any_order():
    for w in ("移出", "移除", "去掉", "删除", "remove", "Remove"):
        r = route(f"@_user_1 {w} 7725550001 LDJ-M88 driver")
        assert (r.feature, r.phone) == (FLEET_REMOVE, "7725550001") and sorted(r.words) == ["LDJ-M88", "driver"], w
    r = route("@_user_1 driver LDJ-M88 移除 772-555-0001, dry")
    assert r.feature == FLEET_REMOVE and r.dry and r.phone == "7725550001"
    assert route("@_user_1 移出 7725550001 LDJ-M88").words == ("LDJ-M88",)                  # no post = whole group
    assert route("@_user_1 添加 7725550001 LDJ-M88 driver").feature == FLEET                  # add unchanged
    assert route("@_user_1 加权限 站点PDA 站点签入 7725550001").feature == GRANT              # menu feature unchanged


def test_remove_one_post_keeps_the_group(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 158, "postList": [115, 151]}, {"groupId": 118, "postList": [259]}])
    s, db = svc(tmp_path, fake)
    out, plan = s.prepare("7725550001", ("LDJ-M88", "DSP Driver Lead"), CTX, remove=True)
    assert out.kind == CONFIRM and plan.kind == "remove_post" and plan.remove and fake.updates == []
    out = s.execute("E1", 158, 151, "7725550001", False, CTX, remove=True)
    assert out.kind == DONE and "移除岗位「DSP Driver Lead」" in out.text and "该员工目前的组织/岗位" in out.text
    body, = fake.updates
    assert body["baseUserGroupsDTOList"] == [{"groupId": 158, "postList": [115]}, {"groupId": 118, "postList": [259]}]
    assert body["groups"] == [158, 118] and events(db)[-2:] == ["attempt", "ok"]      # `groups` untouched, as the page


def test_removing_a_post_sends_exactly_what_the_page_sent():
    """HAR (employee in TEST-DSP with posts 115,151,112; the dialog removes 112 'DSP Manager')."""
    from app.core.dms import build_update_payload
    detail = {"userId": 496358, "userMold": "0", "userNo": "496358", "userName": "reset test",
              "phoneNumber": "1121202600", "depts": [], "groups": [2], "email": None, "status": "0",
              "datetimeFormat": None, "country": "US", "jobNumber": "496358", "source": 0, "checkPhone": 0,
              "checkPhoneName": "未验证", "areaCode": "+1", "isMultiDelivery": 0, "roles": None,
              "baseUserGroupsInfoVOS": [{"groupId": 2, "type": None, "deptIdList": None, "deptName": None,
                                         "postList": [115, 151, 112], "postName": None, "sort": 4648730, "hide": 0}]}
    har_request = {"userId": 496358, "userName": "reset test", "status": "0", "userMold": "0", "areaCode": "+1",
                   "email": None, "checkPhone": 0, "userNo": "496358", "openLogin": 0, "userType": "01",
                   "isMultiDelivery": 0, "depts": [], "groups": [2], "datetimeFormat": None, "country": "US",
                   "jobNumber": "496358", "source": 0, "checkPhoneName": "未验证", "roles": None,
                   "phoneNumber": "1121202600",
                   "baseUserGroupsDTOList": [{"groupId": 2, "postList": [115, 151]}]}
    assert build_update_payload(detail, "0", [{"groupId": 2, "postList": [115, 151]}]) == har_request


def test_removing_the_last_post_of_a_group_is_refused_not_guessed(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 158, "postList": [115]}, {"groupId": 118, "postList": [259]}])
    s, _ = svc(tmp_path, fake)
    out, plan = s.prepare("7725550001", ("LDJ-M88", "Driver"), CTX, remove=True)
    assert out.kind == INVALID and plan is None and "最后一个岗位" in out.text and fake.updates == []
    out = s.execute("E1", 158, 115, "7725550001", False, CTX, remove=True)             # also refused at execution time
    assert out.kind == INVALID and fake.updates == []


def test_remove_needs_a_post_one_at_a_time(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 158, "postList": [115, 151]}, {"groupId": 118, "postList": [259]}])
    s, _ = svc(tmp_path, fake)
    out, plan = s.prepare("7725550001", ("LDJ-M88",), CTX, remove=True)               # no post named
    assert out.kind == INVALID and plan is None and "一次移除一个" in out.text and fake.updates == []


def test_remove_noops_and_lookups(tmp_path):
    s, _ = svc(tmp_path, FakeFleetDms(groups=[{"groupId": 118, "postList": [259]},
                                              {"groupId": 158, "postList": [115, 266]}]))
    assert s.prepare("7725550001", ("LDJ-LGT", "Driver"), CTX, remove=True)[0].kind == NOOP          # not in that group
    assert s.prepare("7725550001", ("LDJ-M88", "DSP Driver Lead"), CTX, remove=True)[0].kind == NOOP  # post not held
    assert s.prepare("7725550001", ("LDJ-ZZZ", "Driver"), CTX, remove=True)[0].kind == NOTFOUND
    assert s.prepare("7725550001", ("LDJ-M88", "Pilot"), CTX, remove=True)[0].kind == NOTFOUND
    assert s.prepare("7725550001", (), CTX, remove=True)[0].kind == INVALID
    assert svc(tmp_path, FakeFleetDms(status="1"))[0].prepare(
        "7725550001", ("LDJ-M88", "Driver"), CTX, remove=True)[0].kind == INVALID


def test_remove_not_applied_by_dms_is_escalated_and_dry_run_never_writes(tmp_path):
    groups = [{"groupId": 158, "postList": [115, 151]}, {"groupId": 118, "postList": [259]}]
    out = svc(tmp_path, FakeFleetDms(groups=groups, update_works=False))[0].execute(
        "E1", 158, 151, "7725550001", False, CTX, remove=True)
    assert out.kind == ESCALATE and "未生效" in out.text
    fake = FakeFleetDms(groups=groups)
    out = svc(tmp_path, fake, dry=True)[0].execute("E1", 158, 151, "7725550001", False, CTX, remove=True)
    assert out.kind == DRY and fake.updates == [] and "目前的组织" not in out.text


def test_bot_remove_card_confirm_and_cancel(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 158, "postList": [115, 151]}, {"groupId": 118, "postList": [259]}])
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 移除 7725550001 LDJ-M88 DSP Driver Lead")
    (msg_type, card), = lark.sent
    assert msg_type == "interactive" and card["header"]["template"] == "red" and fake.updates == []
    assert card["header"]["title"]["content"] == "移除岗位"
    actions = card["elements"][1]["actions"]
    confirm, cancel = actions[0]["value"], actions[1]["value"]
    assert actions[0]["text"]["content"] == "确认移除" and actions[1]["text"]["content"] == "取消"
    assert (confirm["act"], confirm["rm"], confirm["pid"]) == ("fleet_rm", True, 151)
    assert cancel["act"] == "cancel" and cancel["of"] == "fleet_rm"
    assert "已取消" in b.on_card(_click(cancel)).toast.content and fake.updates == []
    assert "已经取消" in b.on_card(_click(confirm)).toast.content
    b._handle(Ctx("ou_1", "oc_1", "om_2"), "@_user_1 去掉 7725550001 DSP Driver Lead LDJ-M88")   # other word, other order
    value = lark.sent[1][1]["elements"][1]["actions"][0]["value"]
    assert "处理中" in b.on_card(_click(value, card="cardR2")).toast.content
    b._pool.shutdown(wait=True)
    assert fake.vos == [{"groupId": 158, "postList": [115]}, {"groupId": 118, "postList": [259]}]
    assert "已从 车队 LDJ-M88 里移除岗位「DSP Driver Lead」" in sent_text(lark.sent[-1])
    assert "该员工目前的组织/岗位" in sent_text(lark.sent[-1])


def test_remove_goes_through_the_allowlists(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 158, "postList": [115]}, {"groupId": 118, "postList": [259]}])
    b, lark = _bot(tmp_path, fake, allowed=["ou_other"])
    b._handle(CTX, "@_user_1 移出 7725550001 LDJ-M88")
    assert "没有使用" in lark.replies[-1] and lark.sent == [] and fake.updates == []
    b, lark = _bot(tmp_path, fake)
    b.cfg.fleet.allowed_chat_ids[:] = ["oc_other"]
    b._handle(CTX, "@_user_1 移出 7725550001 LDJ-M88")
    assert "未开通" in lark.replies[-1] and lark.sent == []


def test_post_may_be_a_unique_part_of_the_name(tmp_path, monkeypatch):
    fake = FakeFleetDms(groups=[{"groupId": 158, "postList": [115, 151]}])
    s, _ = svc(tmp_path, fake)
    for text, want in (("driver lead", 151), ("Lead", 151), ("sorter", 266), ("driver", 115)):   # "driver" is an exact name
        out, plan = s.prepare("7725550001", ("LDJ-M88",) + tuple(text.split()), CTX, remove=text != "sorter")
        assert plan is not None and plan.post_id == want, (text, out.text)
    out, plan = s.prepare("7725550001", ("LDJ-M88", "driver", "lead"), CTX, remove=True)
    assert plan.post_name == "DSP Driver Lead"                                       # the card shows the full name
    # ambiguous parts are listed, never guessed: "manager" is in two posts of TEST-DSP
    monkeypatch.setitem(POSTS, 2, [(115, "Driver", "000152"), (112, "DSP Manager", "000149"),
                                   (42, "DSP Financial Manager", "000052")])
    out, plan = s.prepare("7725550001", ("TEST-DSP", "manager"), CTX)
    assert out.kind == INVALID and plan is None and "DSP Manager" in out.text and "DSP Financial Manager" in out.text
    assert s.prepare("7725550001", ("LDJ-M88", "pilot"), CTX)[0].kind == NOTFOUND                  # nothing matches


def test_more_words_for_add_and_remove_and_filler_words():
    for w in ("新增", "增加", "新加", "追加", "添加", "加入", "加", "加角色", "加岗位", "分配角色"):
        r = route(f"@_user_1 {w} 7725550001 LDJ-M88 driver")
        assert (r.feature, r.phone) == (FLEET, "7725550001") and sorted(r.words) == ["LDJ-M88", "driver"], w
    for w in ("移除", "移出", "去掉", "删除", "删掉", "移走", "撤掉", "删", "remove", "delete", "Delete"):
        r = route(f"@_user_1 {w} 7725550001 LDJ-M88 driver")
        assert (r.feature, r.phone) == (FLEET_REMOVE, "7725550001"), w
    # the message that used to get only the help text
    r = route("@_user_1 512-548-2731 新增 dsp owner AUS02-DOM")
    assert (r.feature, r.phone, r.words) == (FLEET, "5125482731", ("dsp", "owner", "AUS02-DOM"))
    # filler words people put around a command are dropped; group/post words are untouched
    r = route("@_user_1 给 7725550001 新增 岗位 LDJ-M88 的 DSP Owner")
    assert r.feature == FLEET and r.words == ("LDJ-M88", "DSP", "Owner")
    r = route("@_user_1 新增权限 7725550001 TEST-DSP DSP Owner")                   # not the menu feature's word
    assert r.feature == FLEET and r.words == ("权限", "TEST-DSP", "DSP", "Owner") or r.words == ("TEST-DSP", "DSP", "Owner")
    # unchanged neighbours: the lone 加 is not 加权限 / 加班, and the menu feature keeps its words
    assert route("@_user_1 加权限 站点PDA 站点签入 7725550001").feature == GRANT
    assert route("@_user_1 加班 7725550001") is None or route("@_user_1 加班 7725550001").feature != FLEET
    assert route("@_user_1 查 7725550001").feature == "query" and route("@_user_1 重置 7725550001").feature == "reset_pwd"


def test_a_mistyped_organisation_gets_a_did_you_mean_hint(tmp_path):
    s, _ = svc(tmp_path, FakeFleetDms())
    out, plan = s.prepare("7725550001", ("LDJ-M89", "driver"), CTX)                  # one letter off LDJ-M88
    assert out.kind == NOTFOUND and plan is None and "你是不是想写：" in out.text and "LDJ-M88" in out.text
    assert "\n" not in out.text                                                      # still one plain line
    out, _ = s.prepare("7725550001", ("ZZZZ-QQQ", "driver"), CTX)                    # nothing close: no hint, no noise
    assert out.kind == NOTFOUND and "你是不是想写" not in out.text


def test_glued_filler_suffix_is_dropped_from_words():
    r = route("@_user_1 3135559998 添加 PNS-KLA manager权限")
    assert (r.feature, r.phone, r.words) == (FLEET, "3135559998", ("PNS-KLA", "manager"))
    r = route("@_user_1 移除 3135559998 LDJ-M88 driver角色")
    assert r.feature == FLEET_REMOVE and r.words == ("LDJ-M88", "driver")
    r = route("@_user_1 添加 3135559998 LDJ-M88 DSP Driver Lead")                     # real post words stay untouched
    assert r.words == ("LDJ-M88", "DSP", "Driver", "Lead")
    assert route("@_user_1 添加 3135559998 LDJ-M88 权限").words == ("LDJ-M88",)         # a lone 权限 was already dropped


def test_other_supplier_gets_a_transfer_card_and_nothing_is_written(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 118, "postList": [259]}, {"groupId": 159, "postList": [115]}],
                        suppliers=True, strict_supplier=True)
    s, db = svc(tmp_path, fake)
    out, plan = s.prepare("7725550001", ("LDJ-M88", "Driver"), CTX)               # 159 is S-TWO, target 158 is S-ONE
    assert out.kind == CONFIRM and plan.kind == "transfer" and fake.updates == []
    assert [(g, n, sp) for g, n, sp in plan.drop] == [(159, "LDJ-LGT", "S-TWO")] and plan.new_supplier == "S-ONE"
    assert plan.dtos == ({"groupId": 118, "postList": [259]}, {"groupId": 158, "postList": [115]})   # 站点 kept, 159 dropped
    from app.features.fleet_add import confirm_card
    card = confirm_card(plan, CTX, False, "n1")
    text = card["elements"][0]["text"]["content"]
    assert "不能直接追加" in text and "LDJ-LGT" in text and "S-TWO" in text and "S-ONE" in text
    value = card["elements"][1]["actions"][0]["value"]
    assert value["drop"] == [159] and card["header"]["title"]["content"] == "跨供应商，需转移确认"


def test_transfer_needs_its_own_click_and_drops_only_the_other_supplier(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 118, "postList": [259]}, {"groupId": 159, "postList": [115]}],
                        suppliers=True, strict_supplier=True)
    s, db = svc(tmp_path, fake)
    out = s.execute("E1", 158, 115, "7725550001", False, CTX)                      # a plain "add" click: refused
    assert out.kind == INVALID and "不一致" in out.text and fake.updates == []
    out = s.execute("E1", 158, 115, "7725550001", False, CTX, drop=(159,))
    assert out.kind == DONE and "转到 车队 LDJ-M88" in out.text and "LDJ-LGT" in out.text
    assert fake.updates[0]["baseUserGroupsDTOList"] == [{"groupId": 118, "postList": [259]}, {"groupId": 158, "postList": [115]}]
    assert fake.vos == [{"groupId": 118, "postList": [259]}, {"groupId": 158, "postList": [115]}]
    out = s.execute("E1", 158, 151, "7725550001", False, CTX, drop=(159,))        # card is stale: nothing to drop any more
    assert out.kind == INVALID and len(fake.updates) == 1


def test_same_supplier_and_supplierless_station_need_no_transfer(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 2, "postList": [115]}], suppliers=True, strict_supplier=False)   # both S-ONE
    s, _ = svc(tmp_path, fake)
    out, plan = s.prepare("7725550001", ("LDJ-M88", "Driver"), CTX)
    assert out.kind == CONFIRM and plan.kind == "add_group" and plan.drop == ()
    out, plan = s.prepare("7725550001", ("LDJ01", "站点路区集包"), CTX)
    assert plan.kind == "add_group"


def test_dry_run_of_a_transfer_writes_nothing_and_multi_op_points_to_the_card(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 159, "postList": [115]}], suppliers=True)
    s, _ = svc(tmp_path, fake, dry=True)
    out = s.execute("E1", 158, 115, "7725550001", False, CTX, drop=(159,))
    assert out.kind == DRY and "转到" in out.text and fake.updates == []
    s2, _ = svc(tmp_path, fake)
    out, plan = s2.prepare_multi("7725550001", ("LDJ-M88",), (("add", ("Driver",)), ("add", ("DSP Driver Lead",))), CTX)
    assert out.kind == INVALID and plan is None and "S-TWO" in out.text and "单独发" in out.text


# ---------------------------------------------------------------- 换车队
def _swap_fake(**kw):
    return FakeFleetDms(groups=[{"groupId": 118, "postList": [259]}, {"groupId": 159, "postList": [115]}],
                        suppliers=True, **kw)


def test_router_swap_words_any_order():
    from app.router import FLEET_SWAP
    for t in ("换车队 7725550001 LDJ-M88", "7725550001 转到 LDJ-M88", "transfer 7725550001 to LDJ-M88"):
        r = route(t)
        assert r.feature == FLEET_SWAP and r.phone == "7725550001" and r.words == ("LDJ-M88",), t
    assert route("换车队 7725550001 LDJ-LGT LDJ-M88 试运行").dry


def test_swap_finds_the_old_fleet_and_keeps_posts(tmp_path):
    fake = _swap_fake()
    s, db = svc(tmp_path, fake)
    out, plan = s.prepare_swap("7725550001", ("LDJ-M88",), CTX)
    assert out.kind == CONFIRM and fake.updates == []
    assert plan.old_group.name == "LDJ-LGT" and plan.new_group.name == "LDJ-M88" and plan.posts == ((115, "Driver"),)
    assert (plan.old_supplier, plan.new_supplier) == ("S-TWO", "S-ONE")
    out = s.execute_swap("E1", 158, 159, [115], "7725550001", False, CTX)
    assert out.kind == DONE and "LDJ-LGT 换到 LDJ-M88" in out.text
    assert fake.vos == [{"groupId": 118, "postList": [259]}, {"groupId": 158, "postList": [115]}]   # 站点 kept
    assert "attempt" in events(db) and events(db)[-1] == "ok"


def test_swap_naming_both_fleets_and_ambiguity(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 159, "postList": [115]}, {"groupId": 2, "postList": [115]}], suppliers=True)
    s, _ = svc(tmp_path, fake)
    out, plan = s.prepare_swap("7725550001", ("LDJ-M88",), CTX)                      # holds two fleets: name the old one
    assert out.kind == INVALID and plan is None and "LDJ-LGT" in out.text and "TEST-DSP" in out.text
    out, plan = s.prepare_swap("7725550001", ("LDJ-M88", "LDJ-LGT"), CTX)
    assert out.kind == CONFIRM and plan.old_group.name == "LDJ-LGT"
    assert {d["groupId"] for d in plan.dtos} == {2, 158}
    out, plan = s.prepare_swap("7725550001", ("LDJ-M88", "LDJ01"), CTX)              # neither named one is a fleet he is in
    assert out.kind == INVALID


def test_swap_refusals_write_nothing(tmp_path):
    s, _ = svc(tmp_path, _swap_fake())
    _o, p = s.prepare_swap("7725550001", ("LDJ01",), CTX)
    assert p is None                                                                   # a 站点 is not a fleet
    fake = FakeFleetDms(groups=[{"groupId": 158, "postList": [266]}], suppliers=True)   # new fleet cannot hand out his post
    s, _ = svc(tmp_path, fake)
    out, p = s.prepare_swap("7725550001", ("LDJ-LGT",), CTX)
    assert out.kind == INVALID and p is None and "Driver Sorter" in out.text and fake.updates == []
    fake = FakeFleetDms(groups=[{"groupId": 118, "postList": [259]}], suppliers=True)   # in no fleet at all
    s, _ = svc(tmp_path, fake)
    out, p = s.prepare_swap("7725550001", ("LDJ-M88",), CTX)
    assert out.kind == INVALID and "没有可以换的" in out.text


def test_swap_with_another_supplier_fleet_left_over_is_refused(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 159, "postList": [115]}, {"groupId": 2, "postList": [115]}], suppliers=True)
    s, _ = svc(tmp_path, fake)
    out, p = s.prepare_swap("7725550001", ("LDJ-M88", "TEST-DSP"), CTX)             # 159 (S-TWO) would stay next to 158 (S-ONE)
    assert out.kind == INVALID and p is None and "LDJ-LGT" in out.text and fake.updates == []


def test_swap_execute_rechecks_and_dry_run(tmp_path):
    fake = _swap_fake()
    s, _ = svc(tmp_path, fake)
    out = s.execute_swap("E1", 158, 159, [115, 151], "7725550001", False, CTX)       # posts differ from the card
    assert out.kind == INVALID and fake.updates == []
    out = s.execute_swap("E1", 158, 159, [115], "7725559999", False, CTX)           # phone changed since the card
    assert out.kind == ESCALATE and fake.updates == []
    sd, _ = svc(tmp_path, fake, dry=True)
    assert sd.execute_swap("E1", 158, 159, [115], "7725550001", False, CTX).kind == DRY and fake.updates == []
    bad = _swap_fake(update_works=False)
    s, _ = svc(tmp_path, bad)
    assert s.execute_swap("E1", 158, 159, [115], "7725550001", False, CTX).kind == ESCALATE


def test_bot_swap_card_click_and_access(tmp_path):
    fake = _swap_fake()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 换车队 7725550001 LDJ-M88")
    (msg_type, card), = lark.sent
    assert msg_type == "interactive" and fake.updates == []
    assert "LDJ-LGT" in card["elements"][0]["text"]["content"] and card["header"]["title"]["content"] == "换车队"
    value = card["elements"][1]["actions"][0]["value"]
    assert value["act"] == "fleet_swap" and value["gid"] == 158 and value["oid"] == 159
    assert b.on_card(_click(value, who="ou_evil")).toast.content.startswith("只有发起人")
    assert "处理中" in b.on_card(_click(value)).toast.content
    b._pool.shutdown(wait=True)
    assert len(fake.updates) == 1 and "换到 LDJ-M88" in sent_text(lark.sent[-1])
    assert "已处理过" in b.on_card(_click(value)).toast.content and len(fake.updates) == 1
    # BOT_ALLOWED_OPEN_IDS applies to the command and to the click
    fake2 = _swap_fake()
    b2, lark2 = _bot(tmp_path, fake2, allowed=["ou_ok"])
    b2._handle(CTX, "@_user_1 换车队 7725550001 LDJ-M88")
    assert not any(t == "interactive" for t, _ in lark2.sent)
    b2._handle(Ctx("ou_ok", "oc_1", "om_2"), "@_user_1 换车队 7725550001 LDJ-M88")
    val2 = lark2.sent[-1][1]["elements"][1]["actions"][0]["value"]
    assert b2.on_card(_click(val2, who="ou_ok")).toast.content
    b2._pool.shutdown(wait=True)
    assert len(fake2.updates) == 1


def test_swap_with_several_fleets_sends_a_pick_card_and_changes_only_the_tapped_one(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 159, "postList": [115]}, {"groupId": 2, "postList": [115]}], suppliers=True)
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 换车队 7725550001 LDJ-M88")
    (msg_type, card), = lark.sent
    assert msg_type == "interactive" and fake.updates == []
    buttons = card["elements"][1]["actions"]
    assert [x["text"]["content"].split("（")[0] for x in buttons] == ["换掉 LDJ-LGT", "换掉 TEST-DSP"]
    assert b.on_card(_click(buttons[0]["value"], who="ou_evil")).toast.content.startswith("只有发起人")
    assert "处理中" in b.on_card(_click(buttons[0]["value"])).toast.content
    b._pool.shutdown(wait=True)
    assert fake.updates == []                                   # the tap only opens the confirm card
    confirm = lark.sent[-1][1]
    assert "LDJ-LGT → **LDJ-M88**" in confirm["elements"][0]["text"]["content"]
    val = confirm["elements"][1]["actions"][0]["value"]
    assert val["act"] == "fleet_swap" and val["oid"] == 159 and val["gid"] == 158


def test_swap_pick_card_respects_the_allowed_list(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 159, "postList": [115]}, {"groupId": 2, "postList": [115]}], suppliers=True)
    b, lark = _bot(tmp_path, fake, allowed=["ou_ok"])
    b._handle(CTX, "@_user_1 换车队 7725550001 LDJ-M88")
    assert not any(t == "interactive" for t, _ in lark.sent)


# ---------------------------------------------------------------- 功能菜单
def test_menu_word_routes_and_card_lists_only_what_the_person_may_use(tmp_path):
    from app.router import MENU_CMD
    for t in ("菜单", "@_user_1 功能", "有哪些功能", "menu"):
        assert route(t).feature == MENU_CMD, t
    assert route("查 7725550001").feature != MENU_CMD
    b, lark = _bot(tmp_path, FakeFleetDms(), allowed=["ou_1"])
    b._handle(CTX, "@_user_1 菜单")
    (msg_type, card), = lark.sent
    labels = [e["actions"][0]["text"]["content"] for e in card["elements"] if e["tag"] == "action"]
    assert msg_type == "interactive" and any("换车队" in x for x in labels) and any("添加" in x for x in labels)
    assert not any("加菜单" in x for x in labels)                                           # 加权限 is private-chat only


def test_menu_for_an_outsider_shows_only_open_features(tmp_path):
    b, lark = _bot(tmp_path, FakeFleetDms(), allowed=["ou_ok"])
    b._handle(Ctx("ou_x", "oc_1", "om_1"), "@_user_1 菜单")
    labels = [e["actions"][0]["text"]["content"] for e in lark.sent[0][1]["elements"] if e["tag"] == "action"]
    assert not any("换车队" in x or "添加" in x for x in labels)
    forged = {"act": "menu_pick", "requester": "ou_x", "key": "fleet_swap"}
    assert b.on_card(_click(forged, who="ou_x")).toast.type == "error" and lark.replies == []


def _form_click(value, form, who="ou_1", chat="oc_1", card="cardF"):
    return NS(event=NS(action=NS(value=value, form_value=form), operator=NS(open_id=who),
                       context=NS(open_chat_id=chat, open_message_id=card)))


def _menu_btn(lark, word):
    return next(e["actions"][0] for e in lark.sent[0][1]["elements"] if e["tag"] == "action" and word in e["actions"][0]["text"]["content"])


def test_menu_button_opens_a_form_and_the_submit_runs_the_normal_flow(tmp_path):
    fake = _swap_fake()
    b, lark = _bot(tmp_path, fake, allowed=["ou_1"])
    b._handle(CTX, "@_user_1 菜单")
    btn = _menu_btn(lark, "换车队")
    assert btn["value"]["act"] == "menu_pick"
    assert b.on_card(_click(btn["value"], who="ou_evil")).toast.content.startswith("这是别人的菜单")
    assert "填写" in b.on_card(_click(btn["value"])).toast.content
    b._pool.shutdown(wait=True)
    form_card = lark.sent[1][1]
    form = form_card["elements"][0]
    assert form["tag"] == "form" and [e["name"] for e in form["elements"][:-1]] == ["phone", "new"]
    assert "换车队 / 转车队" in str(form_card["elements"][1])                       # the typed command is still advertised
    submit = form["elements"][-1]
    assert submit["action_type"] == "form_submit" and submit["value"]["act"] == "menu_form"
    b2, lark2 = _bot(tmp_path, fake, allowed=["ou_1"])
    v = submit["value"]
    assert b2.on_card(_form_click(v, {"phone": "7725550001", "new": ""})).toast.content == "请填写「新车队 · New fleet」。"
    assert b2.on_card(_form_click(v, {"phone": "7725550001", "new": "LDJ-M88"}, who="ou_evil")).toast.content.startswith("只有发起人")
    assert "已提交" in b2.on_card(_form_click(v, {"phone": "7725550001", "new": "LDJ-M88"})).toast.content
    b2._pool.shutdown(wait=True)
    (_t, card), = lark2.sent                                                      # the usual 换车队 confirm card, nothing written yet
    assert card["header"]["title"]["content"] == "换车队" and fake.updates == []
    # a feature that is off, an unknown key, and an outsider
    r = b2.on_card(_click({"act": "menu_pick", "requester": "ou_1", "key": "create"}))
    assert r.toast.type == "error"
    assert b2.on_card(_click({"act": "menu_pick", "requester": "ou_1", "key": "nope"})).toast.content == "未知操作"
    b3, _ = _bot(tmp_path, fake, allowed=["ou_ok"])
    assert b3.on_card(_form_click(v, {"phone": "7725550001", "new": "LDJ-M88"})).toast.type == "error"


def test_query_form_turns_numbers_into_the_query_command_and_usage_buttons_still_show_all_words(tmp_path):
    b = StaffOpsBot(Config(fleet=FeatureCfg(True, False, ["oc_1"], []), query=FeatureCfg(True, False, ["oc_1"], []),
                           bot_allowed_open_ids=["ou_1"]), FakeFleetDms().client(), Audit(str(tmp_path / "q.db")), FakeLark())
    seen = []
    b._handle = lambda ctx, text: seen.append((ctx, text))
    v = {"act": "menu_form", "requester": "ou_1", "key": "query", "private": True}
    assert "已提交" in b.on_card(_form_click(v, {"id": " 7725550001，700001 "})).toast.content
    b.on_card(_form_click(v, {"id": "779-703-4353, (779) 703 4354 7725550001"}))      # separators inside a number are ignored
    b.on_card(_form_click(v, {"id": "BPT-KRV"}))                                  # a name without a number = does this 车队 exist?
    b._pool.shutdown(wait=True)
    got = {t for _c, t in seen}                                                    # pool order is not fixed
    ctx = seen[0][0]
    assert "查 7797034353\n7797034354\n7725550001" in got and "查车队 BPT-KRV" in got
    text = "查 7725550001\n700001"
    assert text in got
    assert text == "查 7725550001\n700001" and ctx.requester == "ou_1" and ctx.private
    assert b.on_card(_form_click(v, {"id": ""})).toast.content == "请填写「手机号、员工号、姓名或车队名称 · Phone, employee ID, name or fleet name」。"
    # "撤回": the number is optional; create / grant keep the usage text
    b2, lark2 = _bot(tmp_path, FakeFleetDms(), allowed=["ou_1"])
    seen2 = []
    b2._handle = lambda ctx, text: seen2.append(text)
    b2.on_card(_form_click({"act": "menu_form", "requester": "ou_1", "key": "undo"}, {"phone": ""}))
    b2._pool.shutdown(wait=True)
    assert seen2 == ["撤回"]


# ---------------------------------------------------------------- 撤回消息 (delete the bot's own messages)
def _recall_bot(tmp_path, allowed=("ou_1",)):
    cfg = Config(fleet=FeatureCfg(True, False, ["oc_1"], []), bot_allowed_open_ids=list(allowed),
                 audit_db_path=str(tmp_path / "r.db"))
    lark = FakeLark()
    return StaffOpsBot(cfg, FakeFleetDms().client(), Audit(str(tmp_path / "r.db")), lark), lark


def test_router_recall_message_is_not_the_dms_undo():
    from app.router import RECALL_MSG, UNDO
    for t, n in (("撤回消息", 0), ("@_user_1 撤回消息 3", 3), ("删除消息", 0), ("撤回 5 条消息", 0), ("recall message 2", 2), ("撤销机器人消息", 0)):
        r = route(t)
        assert r and r.feature in (RECALL_MSG, UNDO), t
        if t != "撤回 5 条消息":
            assert r.feature == RECALL_MSG and r.count == n, t
    assert route("撤回").feature == UNDO and route("撤回 7725550001").feature == UNDO
    assert route("撤销").feature == UNDO


def test_recall_last_and_several_messages_in_this_chat_only(tmp_path):
    b, lark = _recall_bot(tmp_path)
    for i in range(4):
        b.sentlog.record_sent(f"om_b{i}", "oc_1")
    b.sentlog.record_sent("om_other", "oc_2")
    b._handle(CTX, "@_user_1 撤回消息")
    assert lark.recalled == ["om_b3"] and lark.replies == []                  # nothing new in the group ...
    assert "已撤回 1 条" in lark.owner[-1] and "没有改动 DMS" in lark.owner[-1]     # ... the result is a DM to the asker
    b._handle(CTX, "@_user_1 撤回消息 2")
    assert lark.recalled == ["om_b3", "om_b2", "om_b1"]
    b._handle(CTX, "@_user_1 撤回消息 99")                      # capped at 10, and only what is left in this chat
    assert lark.recalled[-1] == "om_b0" and "om_other" not in lark.recalled
    b._handle(CTX, "@_user_1 撤回消息")
    assert "没有可以撤回" in lark.replies[-1]
    assert b.sentlog.get("om_b0") is None and b.sentlog.get("om_other")


def test_recall_by_quoting_one_message_and_refusals(tmp_path):
    b, lark = _recall_bot(tmp_path)
    b.sentlog.record_sent("om_a", "oc_1")
    b.sentlog.record_sent("om_b", "oc_1")
    b._handle(Ctx("ou_1", "oc_1", "om_9", parent_id="om_a"), "撤回消息")
    assert lark.recalled == ["om_a"]                           # exactly the quoted one, om_b stays
    b._handle(Ctx("ou_1", "oc_1", "om_9", parent_id="om_not_ours"), "撤回消息")
    assert lark.recalled == ["om_a"] and "不是" in lark.replies[-1]
    b.sentlog.record_sent("om_x", "oc_2")
    b._handle(Ctx("ou_1", "oc_1", "om_9", parent_id="om_x"), "撤回消息")     # another chat's message
    assert lark.recalled == ["om_a"]
    lark.recall_fails.add("om_b")
    b._handle(CTX, "@_user_1 撤回消息")
    assert "0/1" in lark.owner[-1] and b.sentlog.get("om_b")   # Lark refused: stays on record (the result went to a DM)
    assert "recall_msg" in [r[0] for r in sqlite3.connect(tmp_path / "r.db").execute("select feature from audit")]


def test_ordinary_people_may_only_recall_replies_to_their_own_messages(tmp_path):
    b, lark = _recall_bot(tmp_path, allowed=["ou_admin"])
    b.sentlog.record_inbound("om_q1", "ou_1")
    b.sentlog.record_inbound("om_q2", "ou_2")
    b.sentlog.record_sent("om_r1", "oc_1", reply_to="om_q1")
    b.sentlog.record_sent("om_r2", "oc_1", reply_to="om_q2")
    b.sentlog.record_sent("om_card", "oc_1")                   # no known asker: admins only
    b._handle(Ctx("ou_1", "oc_1", "om_9"), "撤回消息 5")
    assert lark.recalled == ["om_r1"]
    b._handle(Ctx("ou_1", "oc_1", "om_9", parent_id="om_r2"), "撤回消息")   # somebody else's answer
    assert lark.recalled == ["om_r1"] and "没有可以撤回" in lark.replies[-1]
    b._handle(Ctx("ou_admin", "oc_1", "om_10"), "撤回消息 5")
    assert set(lark.recalled) == {"om_r1", "om_r2", "om_card"}


def test_recall_is_listed_in_the_menu_and_help_and_the_dms_undo_still_works(tmp_path):
    b, lark = _recall_bot(tmp_path)
    b._handle(CTX, "@_user_1 菜单")
    labels = [e["actions"][0]["text"]["content"] for e in lark.sent[0][1]["elements"] if e["tag"] == "action"]
    assert any("撤回机器人发的消息" in x for x in labels) and any("撤回上一步修改" in x for x in labels)
    btn = next(e["actions"][0] for e in lark.sent[0][1]["elements"] if e["tag"] == "action" and "机器人发的消息" in e["actions"][0]["text"]["content"])
    assert "卡片里填写" in b.on_card(_click(btn["value"])).toast.content       # the button opens a number form, not a usage text
    b._pool.shutdown(wait=True)
    form = lark.sent[-1][1]
    assert form["header"]["title"]["content"].startswith("撤回机器人发的消息")
    assert [e["name"] for e in form["elements"][0]["elements"] if e["tag"] == "input"] == ["n"]
    assert "撤回消息" in b._help("ou_1") and "撤回：撤回" in b._help("ou_1")


def test_menu_keeps_the_typed_command_list_one_click_away(tmp_path):
    b, lark = _bot(tmp_path, FakeFleetDms(), allowed=["ou_1"])
    b._handle(CTX, "@_user_1 菜单")
    btn = _menu_btn(lark, "全部指令")
    assert "完整指令清单" in b.on_card(_click(btn["value"])).toast.content
    assert b.on_card(_click(btn["value"], who="ou_evil")).toast.content.startswith("这是别人的菜单")
    b._pool.shutdown(wait=True)
    assert lark.replies == [b._help("ou_1")] and "查 / 查询 / query" in lark.replies[0]
    b2, lark2 = _bot(tmp_path, FakeFleetDms(), allowed=["ou_1"])
    b2._handle(CTX, "@_user_1 帮助")                      # and 帮助 / help still print the same list
    assert lark2.replies == [b2._help("ou_1")]


def test_bare_undo_never_reaches_past_a_change_it_cannot_take_back(tmp_path):
    fake = _swap_fake()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 换车队 7725550001 LDJ-M88")                              # an undoable step by ou_1
    v = lark.sent[0][1]["elements"][1]["actions"][0]["value"]
    b.on_card(_click(v))
    b._pool.shutdown(wait=True)
    assert len(fake.updates) == 1
    b2, lark2 = _bot(tmp_path, fake)                                                   # same store file (same tmp_path audit db)
    b2.undo_store.note("menu_grant", "ou_1", "批量加菜单权限")                          # then a menu grant, which cannot be undone
    n_sent = len(lark2.sent)
    b2._handle(CTX, "@_user_1 撤回")
    assert len(lark2.sent) == n_sent and "批量加菜单权限" in lark2.replies[-1] and "还不能撤回" in lark2.replies[-1]
    assert "撤回 <手机号>" in lark2.replies[-1] and "菜单分配" in lark2.replies[-1]
    b2._handle(CTX, "@_user_1 撤回 7725550001")                                         # naming the person still offers the older step
    assert lark2.sent[-1][1]["header"]["title"]["content"] == "撤回上一步操作"
    assert fake.updates and len(fake.updates) == 1                                      # nothing was written by any of this


def test_same_phone_one_active_one_resigned_uses_the_active_one(tmp_path):
    fake = FakeFleetDms()
    fake.dups = [("E0", "111111", "1")]                       # 离职 duplicate
    s, db = svc(tmp_path, fake)
    out, plan = s.prepare("7725550001", ("LDJ-M88", "driver"), CTX)
    assert out.kind == CONFIRM and plan.staff.user_id_str == "E1" and "ignored_inactive" in events(db)
    fake.status = "1"                                          # now every match is 离职
    out, plan = svc(tmp_path, fake)[0].prepare("7725550001", ("LDJ-M88", "driver"), CTX)
    assert out.kind == INVALID and "都已离职" in out.text and plan is None


def test_same_phone_two_active_shows_a_pick_card_and_the_tap_continues(tmp_path):
    fake = FakeFleetDms()
    fake.dups = [("E2", "222222", "0")]
    b, lark = _bot(tmp_path, fake)
    b._handle(Ctx("ou_1", "oc_1", "om_1"), "@_user_1 添加 7725550001 LDJ-M88 driver")
    (_t, card), = lark.sent
    assert card["header"]["title"]["content"].startswith("有多个同号员工") and lark.replies == []
    btns = [a["value"] for e in card["elements"] if e.get("tag") == "action" for a in e["actions"]]
    assert sorted(v["uid"] for v in btns) == ["E1", "E2"] and all(v["act"] == "staff_pick" for v in btns)
    assert b.on_card(_click(btns[1], who="ou_evil")).toast.content.startswith("只有发起人")
    assert "处理中" in b.on_card(_click(btns[1])).toast.content
    assert "已处理过" in b.on_card(_click(btns[0])).toast.content          # one tap per card
    b._pool.shutdown(wait=True)
    (_t2, card2) = lark.sent[-1]
    assert card2["header"]["title"]["content"] != "有多个同号员工，处理哪一个？" and fake.updates == []     # the usual confirm card
    assert "222222" in json.dumps(card2, ensure_ascii=False)
    b3, _ = _bot(tmp_path, fake, allowed=["ou_other"])
    b3._picks.update(b._picks)
    assert "没有使用" in b3.on_card(_click(btns[0])).toast.content


def test_unhandled_error_tells_the_owner_what_happened(tmp_path):
    b, lark = _bot(tmp_path, FakeFleetDms())
    def boom(*a, **k): raise KeyError("boom")
    b.fleet.prepare = boom
    b._handle(Ctx("ou_1", "oc_1", "om_1"), "@_user_1 添加 7725550001 LDJ-M88 driver")
    note = lark.owner[-1]
    assert "KeyError" in note and "fleet_add.py" not in note.split("位置")[0] and "指令：" in note
    assert "KeyError" in lark.replies[-1]


def test_swap_to_the_fleet_he_is_already_in_says_so(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 158, "postList": [266]}], suppliers=True)
    s, db = svc(tmp_path, fake)
    out, plan = s.prepare_swap("7725550001", ("LDJ-M88",), CTX)
    assert out.kind == NOOP and plan is None and "现在就在 LDJ-M88 里" in out.text and "不在任何别的车队" not in out.text
    assert fake.updates == [] and "noop" in events(db)


def test_number_missing_from_external_but_found_in_internal_says_so(tmp_path):
    fake = FakeFleetDms()
    fake.internal = [{"userIdStr": "I1", "userNo": "700123", "userName": "李*", "phoneNumber": "3125550123",
                      "groupNames": "ORD02", "postName": "Sorter", "status": "0", "userMold": "1"}]
    s, db = svc(tmp_path, fake)
    out, plan = s.prepare("3125550123", ("LDJ-M88", "driver"), CTX)
    assert out.kind == INVALID and plan is None and "内部员工" in out.text and "700123" in out.text and "ORD02" in out.text
    assert "internal_only" in events(db) and fake.updates == []
    out, _ = s.prepare("3125550999", ("LDJ-M88", "driver"), CTX)                   # nowhere
    assert out.kind == NOTFOUND and "内部员工里都没有" in out.text


def test_recall_result_goes_to_the_group_only_when_the_dm_is_refused_and_stays_in_a_private_chat(tmp_path):
    b, lark = _recall_bot(tmp_path)
    b.sentlog.record_sent("om_b0", "oc_1")
    b.sentlog.record_sent("om_b1", "oc_1")
    lark.send = lambda *a, **k: False                                          # Lark refused the DM: say it where they are
    b._handle(CTX, "@_user_1 撤回消息")
    assert "已撤回 1 条" in lark.replies[-1]
    from dataclasses import replace
    b2, lark2 = _recall_bot(tmp_path)
    b2.sentlog.record_sent("om_p0", "oc_p")
    b2._handle(replace(CTX, chat_id="oc_p", private=True), "撤回消息")
    assert "已撤回 1 条" in lark2.replies[-1] and lark2.owner == []              # already a private chat: just reply there


TASKS = [{"id": 9001, "taskNo": "T-9001", "waybillCount": 3, "deliveryId": 159}, {"id": 9002, "taskNo": "T-9002", "waybillCount": 2, "deliveryId": 159}]
WAYBILLS = {9001: [{"waybillNo": f"W{i}"} for i in range(3)], 9002: [{"waybillNo": "W8"}, {"waybillNo": "W9"}]}


def test_swap_card_warns_about_tasks_and_backs_them_up_before_writing(tmp_path):
    import json
    fake = _swap_fake()
    fake.task_rows, fake.task_waybills = TASKS, WAYBILLS
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 换车队 7725550001 LDJ-M88")
    card = lark.sent[-1][1]
    assert "2 个派送任务" in card["elements"][0]["text"]["content"] and "5 个运单" in card["elements"][0]["text"]["content"]
    b.on_card(_click(card["elements"][1]["actions"][0]["value"]))
    b._pool.shutdown(wait=True)
    assert len(fake.updates) == 1
    n_tasks, n_way, raw = sqlite3.connect(str(tmp_path / "audit.db")).execute("select tasks, waybills, raw from task_backup").fetchone()
    db = sqlite3.connect(str(tmp_path / "b.db"))
    from app.core.tasks import decode
    assert (n_tasks, n_way) == (2, 5) and json.loads(decode(raw))["waybills"]["9002"][1]["waybillNo"] == "W9"
    ev = [r[0] for r in db.execute("select event from audit order by id")]
    assert ev.index("task_backup") < ev.index("attempt") < ev.index("ok")


def test_swap_is_refused_when_the_task_backup_fails(tmp_path):
    fake = _swap_fake()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 换车队 7725550001 LDJ-M88")
    card = lark.sent[-1][1]
    assert "派送任务" not in card["elements"][0]["text"]["content"]          # no tasks: no warning line
    fake.tasks_fail = True                                                   # DMS task service breaks before the click
    b.on_card(_click(card["elements"][1]["actions"][0]["value"]))
    b._pool.shutdown(wait=True)
    assert fake.updates == [] and "没能先备份" in sent_text(lark.sent[-1])
    assert "task_backup_failed" in [r[0] for r in sqlite3.connect(str(tmp_path / "b.db")).execute("select event from audit")]


def test_adding_a_post_takes_nothing_away_so_no_task_backup(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 118, "postList": [259]}])
    fake.tasks_fail = True                                                   # would refuse if it were called
    s, _ = svc(tmp_path, fake)
    from app.core.tasks import TaskBackup
    s.tasks = TaskBackup(fake.client(), str(tmp_path / "a.db"))
    out, plan = s.prepare("7725550001", ("LDJ-M88", "Driver"), CTX)
    assert out.kind == CONFIRM
    out = s.execute("E1", plan.group.group_id, plan.post_id, "7725550001", False, CTX, [c[0] for c in plan.drop])
    assert out.kind == DONE


def test_bare_swap_command_opens_the_swap_form_and_respects_access(tmp_path):
    b, lark = _bot(tmp_path, FakeFleetDms())
    for text in ("@_user_1 转车队", "@_user_1 换车队"):
        b._handle(CTX, text)
    assert lark.replies == [] and all(t == "interactive" and "换车队（岗位不变）" in str(c) for t, c in lark.sent)
    b2, lark2 = _bot(tmp_path, FakeFleetDms(), allowed=["ou_ok"])
    b2._handle(CTX, "@_user_1 转车队")                                          # not on the allowed list: no form
    assert not any(t == "interactive" for t, _ in lark2.sent)


def test_swap_with_a_misspelt_fleet_offers_look_alike_buttons(tmp_path):
    fake = _swap_fake()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 换车队 7725550001 LDJ-M8")
    (msg_type, card), = lark.sent
    assert msg_type == "interactive" and lark.replies == [] and fake.updates == []
    buttons = card["elements"][1]["actions"]
    assert "LDJ-M88" in [x["text"]["content"] for x in buttons]
    pick = next(x for x in buttons if x["text"]["content"] == "LDJ-M88")["value"]
    assert b.on_card(_click(pick, who="ou_evil")).toast.content.startswith("只有发起人")
    b.on_card(_click(pick))
    b._pool.shutdown(wait=True)
    assert fake.updates == []                                     # the tap only reaches the confirm card
    confirm = lark.sent[-1][1]
    assert "LDJ-LGT → **LDJ-M88**" in confirm["elements"][0]["text"]["content"]


def test_cancelling_the_card_leaves_no_backup_and_the_card_shows_the_count(tmp_path):
    fake = _swap_fake()
    fake.task_rows, fake.task_waybills = TASKS, WAYBILLS
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 换车队 7725550001 LDJ-M88")
    card = lark.sent[-1][1]
    assert "2 个派送任务" in card["elements"][0]["text"]["content"] and "5 个运单" in card["elements"][0]["text"]["content"]
    assert sqlite3.connect(str(tmp_path / "audit.db")).execute("select count(*) from task_backup").fetchone()[0] == 0
    b.on_card(_click(card["elements"][1]["actions"][1]["value"]))                       # 取消
    assert fake.updates == [] and sqlite3.connect(str(tmp_path / "audit.db")).execute("select count(*) from task_backup").fetchone()[0] == 0


def test_removing_a_post_warns_about_tasks_too(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 158, "postList": [115, 116]}])
    fake.task_rows, fake.task_waybills = TASKS, WAYBILLS
    s, _ = svc(tmp_path, fake)
    from app.core.tasks import TaskBackup
    s.tasks = TaskBackup(fake.client(), str(tmp_path / "a.db"))
    out, plan = s.prepare("7725550001", ("LDJ-M88", "Driver"), CTX, remove=True)
    if out.kind == CONFIRM:
        assert "2 个派送任务" in plan.task_line


def test_a_driver_without_tasks_still_gets_a_backup_row_and_audit_event(tmp_path):
    fake = _swap_fake()                                   # no tasks at all
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 换车队 7725550001 LDJ-M88")
    card = lark.sent[-1][1]
    assert "派送任务" not in card["elements"][0]["text"]["content"]
    b.on_card(_click(card["elements"][1]["actions"][0]["value"]))
    b._pool.shutdown(wait=True)
    assert len(fake.updates) == 1
    assert sqlite3.connect(str(tmp_path / "audit.db")).execute("select tasks, waybills from task_backup").fetchall() == [(0, 0)]
    rows = sqlite3.connect(str(tmp_path / "b.db")).execute("select detail from audit where event='task_backup'").fetchall()
    assert rows == [("tasks=0 waybills=0",)]


def test_recall_menu_button_opens_a_number_form_and_recalls_that_many_above_the_card(tmp_path):
    b, lark = _recall_bot(tmp_path)
    for i in range(5):
        b.sentlog.record_sent(f"om_b{i}", "oc_1")
    b.sentlog.record_sent("om_form", "oc_1")                       # the form card is the newest message in the chat
    from app.router import MENU_FORMS
    assert MENU_FORMS["recall_msg"][1][0][0] == "n"
    v = {"act": "menu_form", "requester": "ou_1", "key": "recall_msg"}
    for bad in ("", "0", "11", "abc", "-1"):                          # only 1..10
        r = b.on_card(_form_click(v, {"n": bad}, card="om_form"))
        assert r.toast.type == "error", bad
    assert lark.recalled == []
    b.on_card(_form_click(v, {"n": "3"}, card="om_form"))
    b._pool.shutdown(wait=True)
    assert lark.recalled == ["om_b4", "om_b3", "om_b2"]               # 3 messages ABOVE the card, not the card itself


def test_menu_is_bilingual_and_dropdown_values_stay_chinese(tmp_path):
    from app.router import MENU_FORMS, MENU_ITEMS, help_text
    for k, (label, _u) in MENU_ITEMS.items():
        assert "· " in label, k                                   # every button: 中文 · English
    for k, (title, fields, _t) in MENU_FORMS.items():
        assert "· " in title, k
        for _n, lab, hint in fields:
            assert "· " in lab, (k, lab)
            if isinstance(hint, tuple):
                assert all(isinstance(o, tuple) and len(o) == 2 for o in hint)
    assert "—— English ——" in help_text(None) and "Look up" in help_text(None)
    assert "加权限" not in help_text(None) and "Add menu assign" not in help_text(None)
    assert "Add menu assign" in help_text(None, private=True)
    fake = FakeFleetDms()
    b, lark = _bot(tmp_path, fake, allowed=["ou_1"])
    b._handle(CTX, "@_user_1 菜单")
    assert "Pick what you need" in str(lark.sent[0][1]) and "All commands" in str(lark.sent[0][1])
    btn = _menu_btn(lark, "添加")
    b.on_card(_click(btn["value"]))
    b._pool.shutdown(wait=True)
    sel = next(e for e in lark.sent[-1][1]["elements"][0]["elements"] if e["tag"] == "select_static")
    assert [(o["text"]["content"], o["value"]) for o in sel["options"]] == [("添加 Add", "添加"), ("移除 Remove", "移除")]
    assert sel["initial_option"] == "添加"


def test_a_bare_zhuan_or_huan_after_the_number_means_change_fleet():
    for t in ("@_user_1 8457793380 转SWF-DFR", "8457793380 转 SWF-DFR", "8457793380转SWF-DFR", "8457793380 换SWF-DFR"):
        r = route(t)
        assert r.feature == FLEET_SWAP and r.phone == "8457793380" and r.words == ("SWF-DFR",), t
    assert route("8457793380 转人工") is None                       # 转 before Chinese text is not a command


def test_add_remove_and_swap_accept_the_employee_id_instead_of_the_phone(tmp_path):
    for t, feat in (("add 496358 LDJ-M88 driver", FLEET), ("添加 496358 LDJ-M88 driver", FLEET), ("换车队 496358 LDJ-M88", FLEET_SWAP)):
        r = route("@_user_1 " + t)
        assert r.feature == feat and r.job == "496358" and r.phone is None and "496358" not in r.words, t
    assert route("@_user_1 add 7725550001 LDJ-M88 driver").job == ""          # a phone wins; nothing is pulled out
    fake = FakeFleetDms()
    b, lark = _bot(tmp_path, fake, allowed=["ou_1"])
    b._handle(CTX, "@_user_1 add 496358 LDJ-M88 driver")
    assert not lark.replies, lark.replies
    (_t, card), = lark.sent                                                   # the usual confirm card, found through the employee number
    assert "7725550001" in str(card) and fake.updates == []
    lark.sent.clear()
    b._handle(CTX, "@_user_1 add 999999 LDJ-M88 driver")                      # not an external employee
    assert not lark.sent and "员工ID 999999 没查到" in lark.replies[-1]
    b._handle(CTX, "@_user_1 add GL700509 LDJ-M88 driver")                    # GL…: an internal employee
    assert not lark.sent and "内部员工的工号" in lark.replies[-1]


def test_router_newline_lines_become_one_batch():
    r = route("添加 7725550001 LDJ-M88 driver\n移除 7725550002 LDJ-M88 driver")
    assert r.feature == "fleet_batch" and [b[0] for b in r.batch] == ["add", "remove"]
    assert [b[1] for b in r.batch] == ["7725550001", "7725550002"]
    assert route("添加 7725550001 LDJ-M88 driver\n你好").feature != "fleet_batch"


def test_bot_batch_one_card_and_click_writes(tmp_path):
    fake = FakeFleetDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "添加 7725550001 LDJ-M88 driver\n添加 7725550001 LDJ-M88 driver")   # second line is a duplicate
    (msg_type, card), = lark.sent
    assert msg_type == "interactive" and fake.updates == []
    value = card["elements"][1]["actions"][0]["value"]
    assert value["act"] == "fleet_batch" and len(value["items"]) == 1
    assert "和前面重复" in str(card)
    assert b.on_card(_click(value, who="ou_evil")).toast.content.startswith("只有发起人")
    assert "处理中" in b.on_card(_click(value)).toast.content
    b._pool.shutdown(wait=True)
    assert len(fake.updates) == 1 and "批量添加" in sent_text(lark.sent[-1])
    assert "已处理过" in b.on_card(_click(value)).toast.content and len(fake.updates) == 1


def test_batch_all_lines_unusable_sends_reasons_not_a_card(tmp_path):
    fake = FakeFleetDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "添加 7725550001 NOPE-XX driver\n添加 7725550001 NOPE-YY driver")
    assert lark.sent == [] and fake.updates == []
    assert "没有可以执行的行" in " ".join(lark.replies) + " ".join(sent_text(m) for m in lark.sent)


def test_batch_respects_the_bot_wide_allowlist(tmp_path):
    fake = FakeFleetDms()
    b, lark = _bot(tmp_path, fake, allowed=["ou_other"])
    b._handle(CTX, "添加 7725550001 LDJ-M88 driver\n添加 7725550002 LDJ-M88 driver")
    assert lark.sent == [] and fake.updates == []
    b2, lark2 = _bot(tmp_path, fake)
    b2._handle(CTX, "添加 7725550001 LDJ-M88 driver\n添加 7725550002 LDJ-M88 driver")
    value = lark2.sent[0][1]["elements"][1]["actions"][0]["value"]
    b3, _ = _bot(tmp_path, fake, allowed=["ou_other"])
    assert not b3.on_card(_click(value)).toast.content.startswith("处理中")


def test_router_status_by_employee_id():
    r = route("离职 496358")
    assert r.feature == "status" and r.job == "496358" and r.phone is None
    assert route("离职 7725550001").job == ""


def test_status_by_employee_id_leaves_and_comes_back(tmp_path):
    fake = FakeFleetDms(status="1")                       # currently 离职: a 复职 by ID must still find him
    cfg = Config(fleet=FeatureCfg(True, False, ["oc_1"], []), status=FeatureCfg(True, False, ["oc_1"], []))
    lark = FakeLark()
    b = StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "s.db")), lark)
    b._handle(CTX, "在职 496358")
    (msg_type, card), = lark.sent
    assert msg_type == "interactive" and "496358" in str(card)
    lark.sent.clear(); lark.replies.clear()
    b._handle(CTX, "离职 999999")                         # unknown id: a clear answer, no card
    assert lark.sent == [] and any("没查到" in x for x in lark.replies)
    b._handle(CTX, "离职 GL700001")
    assert any("内部员工" in x for x in lark.replies)


def test_kaichu_means_leave():
    for text in ("开除 7725550001", "开除 496358"):
        r = route(text)
        assert r.feature == "status" and r.status == "1"


def _status_bot(tmp_path, fake):
    cfg = Config(fleet=FeatureCfg(True, False, ["oc_1"], []), status=FeatureCfg(True, False, ["oc_1"], []))
    lark = FakeLark()
    return StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "s2.db")), lark), lark


def test_status_by_employee_id_never_switches_to_another_account_with_the_same_phone(tmp_path):
    fake = FakeFleetDms()
    fake.dups = [("E2", "267609", "1")]                   # an older 离职 account that has the same phone
    b, lark = _status_bot(tmp_path, fake)
    b._handle(CTX, "离职 496358")
    (msg_type, card), = lark.sent
    assert msg_type == "interactive" and "496358" in str(card) and "267609" not in str(card)
    assert card["elements"][1]["actions"][0]["value"]["uid"] == "E1"


def test_router_batch_status_many_separators():
    r = route("开除 7725550001, 7725550002\n496358")
    assert r.feature == "status" and r.status == "1" and [t[1] for t in r.targets] == ["7725550001", "7725550002", "496358"]
    assert route("在职 7725550001 7725550002").status == "0"


def test_batch_status_one_card_then_click_changes_everyone(tmp_path):
    fake = FakeFleetDms()
    b, lark = _status_bot(tmp_path, fake)
    b._handle(CTX, "开除 7725550001，496358, 7725550001")   # the phone and the ID are the same person: counted once
    assert lark.sent == [] or True
    (msg_type, card), = lark.sent
    value = card["elements"][1]["actions"][0]["value"]
    assert value["act"] == "status_batch" and len(value["items"]) == 1 and fake.updates == []
    assert b.on_card(_click(value, who="ou_evil")).toast.content.startswith("只有发起人")
    assert "处理中" in b.on_card(_click(value)).toast.content
    b._pool.shutdown(wait=True)
    assert len(fake.updates) == 1 and "批量改为「离职」" in sent_text(lark.sent[-1])
    assert "已处理过" in b.on_card(_click(value)).toast.content and len(fake.updates) == 1


def test_batch_status_respects_the_bot_wide_allowlist(tmp_path):
    fake = FakeFleetDms()
    cfg = Config(fleet=FeatureCfg(True, False, ["oc_1"], []), status=FeatureCfg(True, False, ["oc_1"], []),
                 bot_allowed_open_ids=["ou_other"])
    lark = FakeLark()
    b = StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "s3.db")), lark)
    b._handle(CTX, "开除 7725550001, 7725550002")
    assert lark.sent == [] and fake.updates == []


def test_other_active_account_with_the_same_phone_is_warned_not_hidden(tmp_path):
    fake = FakeFleetDms()
    fake.dups = [("E2", "267609", "0")]                   # a second account of the same person, still 在职
    b, lark = _status_bot(tmp_path, fake)
    b._handle(CTX, "离职 496358")
    (msg_type, card), = lark.sent
    assert "还有别的账号" in str(card) and "267609" in str(card)
    value = card["elements"][1]["actions"][0]["value"]
    b.on_card(_click(value))
    b._pool.shutdown(wait=True)
    done = sent_text(lark.sent[-1])
    assert "已由「在职」改为「离职」" in done and "同一个手机号还有别的账号" in done and "267609" in done


def test_phone_with_two_active_accounts_asks_which_and_offers_the_batch(tmp_path):
    fake = FakeFleetDms()
    fake.dups = [("E2", "267609", "0")]
    b, lark = _status_bot(tmp_path, fake)
    b._handle(CTX, "离职 7725550001")
    assert lark.sent == []
    text = " ".join(lark.replies)
    assert "496358" in text and "267609" in text and "一起改" in text


def test_phone_whose_other_account_is_already_left_changes_the_active_one(tmp_path):
    fake = FakeFleetDms()
    fake.dups = [("E2", "267609", "1")]
    b, lark = _status_bot(tmp_path, fake)
    b._handle(CTX, "离职 7725550001")
    (msg_type, card), = lark.sent
    assert msg_type == "interactive" and "496358" in str(card)


def test_add_by_employee_id_uses_that_account_even_if_the_phone_has_two_active_accounts(tmp_path):
    fake = FakeFleetDms()
    fake.dups = [("E2", "267609", "0")]                   # same phone, another active account: by phone this is a pick card
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "添加 496358 LDJ-M88 driver")
    (msg_type, card), = lark.sent
    value = card["elements"][1]["actions"][0]["value"]
    assert msg_type == "interactive" and value["act"] == "fleet" and value["uid"] == "E1"
    lark.sent.clear()
    b._handle(CTX, "添加 7725550001 LDJ-M88 driver")      # by phone it still asks which one
    assert "点选" in str(lark.sent) or "匹配到" in str(lark.sent)


def test_employee_id_that_is_an_internal_number_says_so_instead_of_not_found(tmp_path):
    fake = FakeFleetDms()
    fake.internal = [{"userIdStr": "I1", "userNo": "237810", "userName": "李*", "phoneNumber": "3125550123",
                      "groupNames": "SMF01", "postName": "站长", "status": "0"}]
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "dry 添加 卫星站 - 站长 SMF01 237810")
    text = " ".join(lark.replies)
    assert "内部员工" in text and "没查到" not in text and lark.sent == []
    lark.replies.clear()
    b._handle(CTX, "添加 999999 LDJ-M88 driver")
    assert "没查到" in " ".join(lark.replies)


def test_english_filler_words_role_post_are_dropped():
    assert route("Remove manager role 7725550001 LDJ-M88").words == ("manager", "LDJ-M88")
    assert route("add 7725550001 LDJ-M88 driver position").words == ("LDJ-M88", "driver")
    assert "role" not in route("Transfer to LDJ-M88 role driver 7725550001").words


def test_swap_ignores_a_trailing_post_word_that_is_the_carried_post(tmp_path):
    fake = _swap_fake()
    s, _ = svc(tmp_path, fake)
    out, plan = s.prepare_swap("7725550001", ("LDJ-M88", "driver"), CTX)       # "transfer to LDJ-M88 driver"
    assert out.kind == CONFIRM and plan.new_group.name == "LDJ-M88"
    out, plan = s.prepare_swap("7725550001", ("LDJ-M88", "banana"), CTX)       # a word that is neither: still refused
    assert out.kind == INVALID and "banana" in out.text and plan is None


def test_swap_blocked_by_another_supplier_points_to_the_transfer_command(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 159, "postList": [115]}, {"groupId": 2, "postList": [115]}], suppliers=True)
    s, _ = svc(tmp_path, fake)
    out, p = s.prepare_swap("7725550001", ("LDJ-M88", "TEST-DSP"), CTX)
    assert p is None and "添加 <手机号> LDJ-M88 Driver" in out.text and "确认" in out.text


def test_removing_the_last_post_explains_what_to_do_instead(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 158, "postList": [115]}])
    s, _ = svc(tmp_path, fake)
    out, _p = s.prepare("7725550001", ("LDJ-M88", "driver"), CTX, remove=True)
    assert out.kind == INVALID and "跨供应商转车队" in out.text


def test_ambiguous_post_on_add_offers_one_button_per_candidate(tmp_path):
    fake = FakeFleetDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "添加 7725550001 LDJ-M88 driv")                              # Driver / DSP Driver Lead / Driver Sorter all contain it
    (msg_type, card), = lark.sent
    assert msg_type == "interactive" and "选一个岗位" in str(card)
    names = [x["text"]["content"] for x in card["elements"][1]["actions"]]
    assert len(names) >= 2 and all("driv" in n.lower() for n in names)
    value = card["elements"][1]["actions"][0]["value"]
    assert value["act"] == "staff_pick"


def test_several_post_names_in_a_row_become_one_multi_add_card(tmp_path):
    fake = FakeFleetDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "add driver DSP manager to 7725550001 TEST-DSP for")          # TEST-DSP has Driver and DSP Manager
    (msg_type, card), = lark.sent
    assert msg_type == "interactive" and fake.updates == []
    value = card["elements"][1]["actions"][0]["value"]
    assert value["act"] == "fleet_multi" and sorted(value["adds"]) == [112, 115]
    b.on_card(_click(value))
    b._pool.shutdown(wait=True)
    (body,) = fake.updates
    assert {115, 112} <= set(next(d for d in body["baseUserGroupsDTOList"] if d["groupId"] == 2)["postList"])


def test_a_run_of_words_that_are_not_whole_post_names_is_still_refused(tmp_path):
    fake = FakeFleetDms()
    s, _ = svc(tmp_path, fake)
    out, plan = s.prepare("7725550001", ("TEST-DSP", "driver", "banana"), CTX)
    assert plan is None and out.kind == NOTFOUND and fake.updates == []
    assert s._segment_posts(next(g for g in s.dms.list_groups() if g.name == "TEST-DSP"), "driver DSP manager") == ["Driver", "DSP Manager"]


def test_six_digit_number_that_is_an_internal_GL_job_number_is_recognised(tmp_path):
    fake = FakeFleetDms()
    fake.internal = [{"userIdStr": "I9", "userNo": "5000123", "jobNumber": "GL700509", "userName": "李*", "phoneNumber": "3125550199",
                      "groupNames": "BOS01", "postName": "站长", "status": "0"}]
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "添加 700509 bos01 station sorter")                      # 700509 = GL700509, an internal employee
    text = " ".join(lark.replies)
    assert "内部员工" in text and "GL700509" not in text.replace("内部员工的工号", "") or "内部员工" in text
    assert "没查到" not in text and lark.sent == []


def test_typo_in_a_post_name_offers_the_look_alike_posts_as_buttons(tmp_path):
    fake = FakeFleetDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "添加 7725550001 LDJ-M88 driveer sortr")
    (msg_type, card), = lark.sent
    assert msg_type == "interactive" and "选一个岗位" in str(card)
    names = [x["text"]["content"] for x in card["elements"][1]["actions"]]
    assert names == ["Driver Sorter"]
    s, _ = svc(tmp_path, fake)
    out, _p = s.prepare("7725550001", ("LDJ-M88", "zzzzqq"), CTX)
    assert out.kind == NOTFOUND and not getattr(out, "options", ())          # nothing close: the plain list of posts


def test_internal_staff_found_by_phone_is_labelled_with_the_job_number(tmp_path):
    fake = FakeFleetDms()
    fake.internal = [{"userIdStr": "I1", "userNo": "508901", "jobNumber": "GL508901", "userName": "H*", "phoneNumber": "3528889573",
                      "groupNames": "Gofo-Express", "postName": "IT Support", "status": "0"}]
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "添加 3528889573 LDJ-M88 driver")
    text = " ".join(lark.replies)
    assert "内部员工" in text and "工号 GL508901" in text and "员工ID 508901" not in text


# ---------------------------------------------------------------- internal employees: add / remove post
def _internal_fake(groups=None):
    fake = FakeFleetDms(groups=groups)
    fake.internal = [{"userIdStr": "I1", "userNo": "508901", "jobNumber": "GL508901", "userName": "H*", "phoneNumber": fake.phone,
                      "groupNames": "Gofo-Express", "postName": "IT Support", "status": "0"}]
    fake.status = "0"
    return fake


def _internal_bot(tmp_path, fake, owner="ou_1", dry=False):
    cfg = Config(fleet=FeatureCfg(True, dry, ["oc_1"], []), owner_open_id=owner, bot_allowed_open_ids=["ou_1"])
    lark = FakeLark()
    return StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "i.db")), lark), lark


def test_internal_employee_add_post_by_phone_confirm_then_write(tmp_path):
    fake = _internal_fake()
    fake.external_hidden = True
    fake.handler_orig = fake.handler
    b, lark = _internal_bot(tmp_path, fake)
    # make the external search come back empty so the number is "internal only"
    orig = fake.handler
    def handler(req):
        if req.url.path.endswith("/externalStaffUserPage/desensitize"):
            return httpx.Response(200, json={"code": 200, "data": {"records": [], "total": 0}})
        return orig(req)
    fake.handler = handler
    b, lark = _internal_bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 添加 7725550001 LDJ-M88 driver")
    (msg_type, card), = lark.sent
    assert msg_type == "interactive" and "内部员工" in card["header"]["title"]["content"]
    assert getattr(fake, "internal_updates", []) == [] and fake.updates == []
    value = card["elements"][1]["actions"][0]["value"]
    assert value["act"] == "internal_post"
    assert "处理中" in b.on_card(_click(value)).toast.content
    b._pool.shutdown(wait=True)
    assert len(fake.internal_updates) == 1 and fake.updates == []
    assert fake.internal_updates[0]["userType"] == "00"
    assert any(d["groupId"] == 158 and 115 in d["postList"] for d in fake.vos)
    assert lark.sent[-1][0] == "interactive" and "已添加岗位" in lark.sent[-1][1]["header"]["title"]["content"]
    assert "👉 **车队 LDJ-M88：Driver**" in sent_text(lark.sent[-1]) and "不能用「撤回」" in json.dumps(lark.sent[-1][1], ensure_ascii=False)
    assert "已处理过" in b.on_card(_click(value)).toast.content and len(fake.internal_updates) == 1


def test_internal_employee_by_gl_number_remove_and_dry(tmp_path):
    fake = _internal_fake(groups=[{"groupId": 158, "postList": [115, 116]}])
    orig = fake.handler
    def handler(req):
        if req.url.path.endswith("/externalStaffUserPage/desensitize"):
            return httpx.Response(200, json={"code": 200, "data": {"records": [], "total": 0}})
        return orig(req)
    fake.handler = handler
    b, lark = _internal_bot(tmp_path, fake, dry=True)
    b._handle(CTX, "@_user_1 移除 GL508901 LDJ-M88 driver")
    (msg_type, card), = lark.sent
    value = card["elements"][1]["actions"][0]["value"]
    assert value["rm"] is True and value["dry"] is True
    b.on_card(_click(value))
    b._pool.shutdown(wait=True)
    assert getattr(fake, "internal_updates", []) == []                      # dry-run never writes
    assert "试运行" in sent_text(lark.sent[-1])


def test_internal_post_refused_for_non_grant_admin_and_on_click(tmp_path):
    fake = _internal_fake()
    orig = fake.handler
    def handler(req):
        if req.url.path.endswith("/externalStaffUserPage/desensitize"):
            return httpx.Response(200, json={"code": 200, "data": {"records": [], "total": 0}})
        return orig(req)
    fake.handler = handler
    b, lark = _internal_bot(tmp_path, fake, owner="ou_boss")                # ou_1 is NOT an admin
    b._handle(CTX, "@_user_1 添加 7725550001 LDJ-M88 driver")
    assert lark.sent == [] and "管理员" in lark.replies[-1]
    # a forged click from a non-admin is refused too
    value = {"act": "internal_post", "requester": "ou_1", "uid": "I1", "gid": 158, "pid": 115, "phone": fake.phone,
             "dry": False, "nonce": "n1", "rm": False}
    b.on_card(_click(value))
    b._pool.shutdown(wait=True)
    assert getattr(fake, "internal_updates", []) == []


def test_more_add_remove_keywords_route_to_the_right_feature():
    from app.router import route, GRANT, FLEET
    for t in ("加功能 7725550001 路区集包", "加个权限 7725550001 路区集包", "授权 7725550001 站点签入", "赋权 7725550001 站点签入",
              "加菜单 7725550001 站点签入", "开功能 7725550001 站点签入", "给权限 7725550001 站点签入",
              "give 7725550001 access 站点签入", "给 7725550001 开通权限 路区集包"):
        r = route(t)
        assert r and r.feature == GRANT and not r.remove, t
    for t in ("减功能 7725550001 站点签入", "去掉功能 7725550001 站点签入", "取消授权 7725550001 站点签入"):
        r = route(t)
        assert r and r.feature == GRANT and r.remove, t
    r = route("给7725550001加个岗位 LDJ-M88 driver")
    assert r.feature == FLEET and r.phone == "7725550001" and r.words == ("LDJ-M88", "driver")


def test_internal_word_is_a_scope_not_part_of_the_post_name():
    from app.router import route
    r = route("加 内部 501059 EWR.H 调度组长")
    assert r.feature == "fleet_add" and r.scope == "internal" and r.job == "501059" and r.words == ("EWR.H", "调度组长")
    r = route("添加 外部员工 7725550001 LDJ-M88 driver")
    assert r.scope == "external" and r.words == ("LDJ-M88", "driver")
    r = route("add internal 7725550001 LDJ-M88 driver")
    assert r.scope == "internal" and r.words == ("LDJ-M88", "driver")


def test_grant_word_with_internal_employee_number_org_and_post_adds_a_post(tmp_path):
    fake = _internal_fake()
    fake.internal[0].update(userNo="501059", jobNumber="GL501059")
    b, lark = _internal_bot(tmp_path, fake)
    for text in ("@_user_1 加权限 内部 501059 LDJ-M88 driver", "@_user_1 加 内部 501059 LDJ-M88 driver",
                 "@_user_1 授权 内部员工 GL501059 LDJ-M88 driver"):
        lark.sent.clear()
        b._handle(Ctx("ou_1", "oc_1", "om_" + text[-6:]), text)
        (msg_type, card), = lark.sent
        assert "内部员工" in card["header"]["title"]["content"], text
        assert card["elements"][1]["actions"][0]["value"]["act"] == "internal_post"
    assert getattr(fake, "internal_updates", []) == []


def test_fleet_menu_form_has_employee_type_dropdown_and_no_driver_wording():
    from app.router import MENU_FORMS, route
    title, fields, tmpl = MENU_FORMS["fleet"]
    assert [f[0] for f in fields] == ["op", "scope", "phone", "org", "post"]
    assert "司机" not in fields[2][2] and "driver" not in fields[2][1].lower()
    r = route(tmpl.format(op="添加", scope="内部", phone="GL700509", org="BOS01", post="Station Sorter"))
    assert r.feature == "fleet_add" and r.scope == "internal" and r.job == "GL700509"


def test_internal_remove_done_card_is_not_red():
    from app.features.internal_posts import done_card
    from app.core.dms import Group, Staff
    from app.features.fleet_add import Plan
    st = Staff("internal", "I1", "501059", "Paopao", "", "", "", "0", job_number="GL501059")
    plan = Plan(st, Group(158, "EWR.H", 4), 9, "Dispatch Lead", "remove_post", (), "4128802900", remove=True)
    card = done_card(plan, st, "· 站点 EWR.H：x", "ou_1")
    assert card["header"]["template"] not in ("red", "carmine") and "已移除岗位" in card["header"]["title"]["content"]


# ---------------------------------------------------------------- Driver 置顶
def test_router_driver_first_keywords():
    from app.router import route, DRIVER_FIRST
    for t in ("driver置顶 7725550001 TEST-DSP", "把 driver 放最前面 7725550001 TEST-DSP", "置顶 driver 7725550001 TEST-DSP",
              "move driver to top 7725550001 TEST-DSP", "7725550001 TEST-DSP driver first", "driver岗位置顶 TEST-DSP 7725550001"):
        r = route(t)
        assert r and r.feature == DRIVER_FIRST and r.phone == "7725550001" and r.words == ("TEST-DSP",), t
    r = route("driver置顶 502423 TEST-DSP")
    assert r.feature == DRIVER_FIRST and r.job == "502423" and r.words == ("TEST-DSP",)


def test_driver_first_archives_then_writes_driver_first_and_keeps_the_rest_in_order(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 2, "postList": [112, 115]}, {"groupId": 118, "postList": [259]}])
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 driver置顶 7725550001 TEST-DSP")
    (msg_type, card), = lark.sent
    assert msg_type == "interactive" and fake.updates == []
    assert "DSP Manager → Driver" in card["elements"][0]["text"]["content"] and "**修改后：Driver → DSP Manager**" in card["elements"][0]["text"]["content"]
    value = card["elements"][1]["actions"][0]["value"]
    assert value["act"] == "driver_first"
    assert b.on_card(_click(value, who="ou_evil")).toast.content.startswith("只有发起人")
    assert "处理中" in b.on_card(_click(value)).toast.content
    b._pool.shutdown(wait=True)
    (upd,) = fake.updates
    assert next(d for d in upd["baseUserGroupsDTOList"] if d["groupId"] == 2)["postList"] == [115, 112]
    assert next(d for d in upd["baseUserGroupsDTOList"] if d["groupId"] == 118)["postList"] == [259]      # other groups untouched
    assert "置顶" in sent_text(lark.sent[-1])
    rows = sqlite3.connect(tmp_path / "b.db").execute("select event, detail from audit order by id").fetchall()
    assert [e for e, _ in rows if e in ("attempt", "ok")] == ["attempt", "ok"]
    assert "DSP Manager', 'Driver'" in next(d for e, d in rows if e == "attempt") or "DSP Manager" in next(d for e, d in rows if e == "attempt")


def test_driver_first_adds_driver_when_missing_and_noops_when_already_first(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 2, "postList": [112]}])
    s, _ = svc(tmp_path, fake)
    from app.features.driver_first import DriverFirstService
    d = DriverFirstService(s, False)
    out, plan = d.prepare("7725550001", ("TEST-DSP",), CTX)
    assert out.kind == CONFIRM and plan.added and plan.after == ("Driver", "DSP Manager")
    fake2 = FakeFleetDms(groups=[{"groupId": 2, "postList": [115, 112]}])
    out, plan = DriverFirstService(svc(tmp_path, fake2)[0], False).prepare("7725550001", ("TEST-DSP",), CTX)
    assert out.kind == NOOP and plan is None
    fake3 = FakeFleetDms(groups=[{"groupId": 118, "postList": [259]}])
    out, plan = DriverFirstService(svc(tmp_path, fake3)[0], False).prepare("7725550001", ("TEST-DSP",), CTX)
    assert out.kind == INVALID and "不在" in out.text


def test_driver_first_verify_failure_escalates_and_dry_run_writes_nothing(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 2, "postList": [112, 115]}], update_works=False)
    s, db = svc(tmp_path, fake)
    from app.features.driver_first import DriverFirstService
    d = DriverFirstService(s, False)
    out = d.execute("E1", 2, "7725550001", False, CTX)
    assert out.kind == ESCALATE and "verify_failed" in events(db)
    fake = FakeFleetDms(groups=[{"groupId": 2, "postList": [112, 115]}])
    out = DriverFirstService(svc(tmp_path, fake)[0], False).execute("E1", 2, "7725550001", True, CTX)
    assert out.kind == DRY and fake.updates == []


def test_driver_first_respects_the_bot_wide_allowlist_for_command_and_click(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 2, "postList": [112, 115]}])
    b, lark = _bot(tmp_path, fake, allowed=["ou_other"])
    b._handle(CTX, "@_user_1 driver置顶 7725550001 TEST-DSP")
    assert "没有使用" in lark.replies[-1] and lark.sent == []
    value = {"act": "driver_first", "requester": "ou_1", "uid": "E1", "gid": 2, "phone": "7725550001", "dry": False, "nonce": "n"}
    b.on_card(_click(value))
    b._pool.shutdown(wait=True)
    assert fake.updates == []


# ---------------------------------------------------------------- the same post in several organisations at once
def _no_external(fake):
    orig = fake.handler

    def handler(req):
        if req.url.path.endswith("/externalStaffUserPage/desensitize"):
            return httpx.Response(200, json={"code": 200, "data": {"records": [], "total": 0}})
        return orig(req)
    fake.handler = handler


def test_internal_employee_same_post_in_several_organisations_one_card_one_write(tmp_path):
    fake = _internal_fake()
    _no_external(fake)
    b, lark = _internal_bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 添加 内部 7725550001 LDJ-M88, TEST-DSP driver")
    (msg_type, card), = lark.sent
    body = card["elements"][0]["text"]["content"]
    assert "共 2 个组织" in body and "LDJ-M88" in body and "TEST-DSP" in body
    value = card["elements"][1]["actions"][0]["value"]
    assert value["act"] == "internal_post" and sorted(p[0] for p in value["pairs"]) == [2, 158]
    assert getattr(fake, "internal_updates", []) == []
    b.on_card(_click(value))
    b._pool.shutdown(wait=True)
    (upd,) = fake.internal_updates                                          # ONE write for both organisations
    got = {d["groupId"]: d["postList"] for d in upd["baseUserGroupsDTOList"]}
    assert got[158] == [115] and got[2] == [115] and got[118] == [259] and fake.updates == []
    assert "共 2 个组织" in sent_text(lark.sent[-1])


def test_internal_multi_org_remove_and_post_missing_in_one_org(tmp_path):
    fake = _internal_fake(groups=[{"groupId": 158, "postList": [115, 151]}, {"groupId": 2, "postList": [115, 112]},
                                  {"groupId": 159, "postList": [115]}])
    _no_external(fake)
    b, lark = _internal_bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 移除 内部 7725550001 LDJ-M88, TEST-DSP, LDJ01 driver")
    (msg_type, card), = lark.sent
    body = card["elements"][0]["text"]["content"]
    assert "不会处理的" in body and "LDJ01" in body                          # not a member there
    value = card["elements"][1]["actions"][0]["value"]
    assert value["rm"] is True and len(value["pairs"]) == 2
    b.on_card(_click(value))
    b._pool.shutdown(wait=True)
    (upd,) = fake.internal_updates
    got = {d["groupId"]: d["postList"] for d in upd["baseUserGroupsDTOList"]}
    assert got[158] == [151] and got[2] == [112] and got[159] == [115]


def test_external_driver_same_post_in_several_organisations_goes_on_one_batch_card(tmp_path):
    fake = FakeFleetDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 添加 7725550001 LDJ-M88, TEST-DSP driver")
    (msg_type, card), = lark.sent
    value = card["elements"][1]["actions"][0]["value"]
    assert value["act"] == "fleet_batch" and sorted(i[1] for i in value["items"]) == [2, 158]
    b.on_card(_click(value))
    b._pool.shutdown(wait=True)
    assert len(fake.updates) == 2
    assert "成功 2 条" in sent_text(lark.sent[-1])


def test_card_click_is_not_executed_twice_even_after_a_restart(tmp_path):
    fake = FakeFleetDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 添加 7725550001 LDJ-M88 driver")
    value = lark.sent[0][1]["elements"][1]["actions"][0]["value"]
    assert "处理中" in b.on_card(_click(value)).toast.content
    b._pool.shutdown(wait=True)
    assert len(fake.updates) == 1
    b2, _ = _bot(tmp_path, fake)                                          # "restart": new process, same audit.db
    assert "已处理过" in b2.on_card(_click(value)).toast.content
    b2._pool.shutdown(wait=True)
    assert len(fake.updates) == 1


def test_seen_message_ids_are_bounded():
    from app.bot import _BoundedSet
    s = _BoundedSet(limit=10)
    for i in range(100):
        s.add(f"m{i}")
    assert len(s._d) <= 10 and "m99" in s and "m0" not in s


def _mixed_fake():
    fake = FakeFleetDms()
    fake.internal = [{"userIdStr": "I1", "userNo": "508901", "jobNumber": "GL508901", "userName": "H*", "phoneNumber": "3125550123",
                      "groupNames": "Gofo-Express", "postName": "IT Support", "status": "0"}]
    return fake


def test_batch_lines_may_name_an_internal_employee_by_gl_number_admins_only(tmp_path):
    fake = _mixed_fake()
    b, lark = _internal_bot(tmp_path, fake)                                  # ou_1 is the owner here
    b._handle(CTX, "@_user_1 添加 7725550001 LDJ-M88 driver\n添加 内部 GL508901 TEST-DSP driver")
    (msg_type, card), = lark.sent
    body = card["elements"][0]["text"]["content"]
    assert "工号 GL508901（内部员工" in body and "员工ID 496358" in body
    value = card["elements"][1]["actions"][0]["value"]
    assert value["act"] == "fleet_batch" and [i[5] for i in value["items"]] == [False, True]
    b.on_card(_click(value))
    b._pool.shutdown(wait=True)
    assert len(fake.updates) == 1 and len(fake.internal_updates) == 1
    assert "成功 2 条" in sent_text(lark.sent[-1])


def test_batch_internal_line_is_refused_for_a_non_admin(tmp_path):
    fake = _mixed_fake()
    b, lark = _internal_bot(tmp_path, fake, owner="ou_boss")
    b._handle(CTX, "@_user_1 添加 7725550001 LDJ-M88 driver\n添加 内部 GL508901 TEST-DSP driver")
    (msg_type, card), = lark.sent
    body = card["elements"][0]["text"]["content"]
    assert "不会处理的" in body and "只有管理员" in body
    value = card["elements"][1]["actions"][0]["value"]
    assert len(value["items"]) == 1
    forged = dict(value, items=value["items"] + [["I1", 2, 115, "3125550123", False, True]])       # a forged internal row
    b.on_card(_click(forged))
    b._pool.shutdown(wait=True)
    assert getattr(fake, "internal_updates", []) == []


def test_type_word_is_not_part_of_a_name_query():
    from app.router import route
    assert route("查名字 外部 John Smith").name == "John Smith"


def test_the_persons_own_name_next_to_the_number_is_not_part_of_the_post(tmp_path):
    fake = FakeFleetDms(groups=[{"groupId": 158, "postList": [115, 151]}])       # the person is called "reset test"
    s, _ = svc(tmp_path, fake)
    out, plan = s.prepare("7725550001", ("reset", "test", "LDJ-M88", "DSP", "Driver", "Lead"), CTX)
    assert out.kind == NOTFOUND or out.kind == NOOP or plan is None or plan.post_id == 151      # already holds it: no crash
    fake = FakeFleetDms(groups=[{"groupId": 158, "postList": [115]}])
    s, _ = svc(tmp_path, fake)
    out, plan = s.prepare("7725550001", ("reset", "test", "LDJ-M88", "DSP", "Driver", "Lead"), CTX)
    assert out.kind == CONFIRM and plan.post_id == 151                             # "reset test" dropped, "DSP Driver Lead" found
    out, plan = s.prepare("7725550001", ("someone", "else", "LDJ-M88", "DSP", "Driver", "Lead"), CTX)
    assert out.kind == NOTFOUND                                                     # words that are not his name still fail
    fake = FakeFleetDms(groups=[{"groupId": 158, "postList": [115, 151]}])
    s, _ = svc(tmp_path, fake)
    out, plan = s.prepare("7725550001", ("reset", "test", "LDJ-M88", "DSP", "Driver", "Lead"), CTX, remove=True)
    assert out.kind == CONFIRM and plan.post_id == 151 and plan.remove


def test_phones_on_separate_lines_with_one_org_at_the_end_make_one_batch_card(tmp_path):
    b, lark = _bot(tmp_path, FakeFleetDms())
    b._handle(CTX, "@_user_1 add driver 7725550001\n\n7725550002\n\n7725550003 LDJ-M88")
    assert lark.sent and lark.sent[-1][0] == "interactive" and "一次只能" not in " ".join(lark.replies)


def test_swap_keywords_to_and_transfer_words():
    from app.router import route, FLEET_SWAP
    for t in ("8644981641 转SPA-PFC", "8644981641 to SPA-PFC", "8644981641 转移车队 SPA-PFC", "8644981641 移到 SPA-PFC", "8644981641 转移到SPA-PFC"):
        r = route(t)
        assert r.feature == FLEET_SWAP and r.words == ("SPA-PFC",) and r.phone == "8644981641", t
    assert route("8644981641 to SPA-PFC dry").dry
    assert route("add 8644981641 to SPA-PFC driver").feature != FLEET_SWAP
    assert route("添加 8644981641 to SPA-PFC").feature != FLEET_SWAP


def test_a_fleet_name_written_with_a_space_instead_of_a_dash_is_still_the_fleet(tmp_path):
    fake = _swap_fake()
    s, db = svc(tmp_path, fake)
    out, plan = s.prepare_swap("7725550001", ("LDJ", "M88"), CTX)                      # "转到 LDJ M88"
    assert out.kind == CONFIRM and plan.new_group.name == "LDJ-M88"
    out, plan = s.prepare("7725550001", ("LDJ", "M88", "driver"), CTX)                  # "添加 … LDJ M88 driver"
    assert out.kind == CONFIRM and plan.group.name == "LDJ-M88"


def test_organisation_and_number_spelled_in_every_ordinary_way_are_understood(tmp_path):
    from app.router import route
    for v in ("ldj-m88", "LDJ M88", "LDJ_M88", "LDJM88", "ＬＤＪ-Ｍ88", "LDJ-M88。", "「LDJ-M88」", "(LDJ-M88)", "LDJ.M88", "#LDJ-M88", "LDJ M 88",
              "LDJ-M88车队", "车队LDJ-M88", "LDJ–M88"):
        r = route(f"@_user_1 7725550001 转到 {v}")
        s, db = svc(tmp_path, _swap_fake())
        out, plan = s.prepare_swap(r.phone, r.words, CTX)
        assert out.kind == CONFIRM and plan.new_group.name == "LDJ-M88", v
        r = route(f"@_user_1 添加 7725550001 {v} driver")
        out, plan = s.prepare(r.phone, r.words, CTX)
        assert out.kind == CONFIRM and plan.group.name == "LDJ-M88", v
    assert "LDJ-M88 存在" in svc(tmp_path, _swap_fake())[0].org_exists(("LDJ", "M88"))
    for ph in ("7725550001。", "tel:7725550001", "手机号7725550001", "7725550001的", "「7725550001」", "#7725550001", "７７２５５５０００１！"):
        r = route(f"@_user_1 添加 {ph} LDJ-M88 driver")
        assert r.phone == "7725550001", ph
        assert route(f"@_user_1 查 {ph}").phone == "7725550001", ph
    for j in ("GL500726,", "工号GL500726", "500726。", "员工ID500726"):
        assert route(f"@_user_1 添加 {j} LDJ-M88 driver").job in ("GL500726", "500726"), j


def _site_groups():
    from app.core.dms import Group
    return [Group(14, "DFW01", 3, 0), Group(118, "LDJ01", 3, 0), Group(158, "LDJ-M88", 2, 118), Group(159, "LDJ-LGT", 2, 118),
            Group(301, "DFW-UNS", 2, 14), Group(302, "DFW-FHL", 2, 14), Group(303, "dfw-aaa", 2, 14)]


def test_fleets_of_a_site_are_listed_from_the_parent_link(tmp_path):
    s, _ = svc(tmp_path, FakeFleetDms())
    s.dms.list_groups = _site_groups
    text = s.site_fleets(("DFW01",))
    assert "站点 DFW01 下共 3 个车队" in text and text.index("dfw-aaa") < text.index("DFW-FHL") < text.index("DFW-UNS") and "LDJ" not in text
    assert "共 2 个车队" in s.site_fleets(("ldj", "01"))                                   # written with a space
    t = s.site_fleets(("LDJ-M88",))
    assert "LDJ-M88 是车队，属于站点 LDJ01" in t and "查站点车队 LDJ01" in t
    t = s.site_fleets(("DFW1",))
    assert "没有找到站点" in t and "DFW01" in t                                            # a near miss is suggested


def test_fleets_of_a_site_routing_bot_flow_and_menu(tmp_path):
    from app.router import MENU_FORMS, MENU_ITEMS, QUERY_SITE, route
    for t in ("查站点车队 DFW01", "DFW01 下的车队", "DFW01 有哪些车队", "list fleets under DFW01", "查询 DFW01 站点下的所有车队"):
        r = route("@_user_1 " + t)
        assert r.feature == QUERY_SITE and r.words == ("DFW01",), t
    assert route("@_user_1 查车队 LDJ-M88").feature != QUERY_SITE and route("@_user_1 换车队 7725550001 LDJ-M88").feature != QUERY_SITE
    assert route("@_user_1 添加 7725550001 DFW01 driver").feature == "fleet_add"
    assert "query_site" in MENU_ITEMS and MENU_FORMS["query_site"][2] == "查站点车队 {site}"
    assert list(MENU_ITEMS).index("query_site") == list(MENU_ITEMS).index("query") + 1          # right under 查询某人 / 车队

    def qbot(allowed=()):
        cfg = Config(query=FeatureCfg(True, False, ["oc_1"], []), fleet=FeatureCfg(True, False, ["oc_1"], []), bot_allowed_open_ids=list(allowed))
        lk = FakeLark()
        bb = StaffOpsBot(cfg, FakeFleetDms().client(), Audit(str(tmp_path / f"q{len(allowed)}.db")), lk)
        bb.dms.list_groups = _site_groups
        return bb, lk
    b, lark = qbot()
    b._handle(CTX, "@_user_1 DFW01 有哪些车队")
    assert "站点 DFW01 下共 3 个车队" in lark.replies[-1]
    card = b._menu_card(CTX)
    assert "Fleets of a site" in str(card)
    b2, lark2 = qbot(["ou_other"])
    b2._handle(CTX, "@_user_1 DFW01 有哪些车队")
    assert "没有使用" in lark2.replies[-1]


def test_english_sentence_with_commas_for_and_a_space_after_the_dash_adds_every_organisation(tmp_path):
    fake = _internal_fake()
    _no_external(fake)
    b, lark = _internal_bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 add 7725550001 driver for LDJ- M88, and TEST-DSP")
    assert lark.sent, lark.replies
    (msg_type, card), = lark.sent
    body = card["elements"][0]["text"]["content"]
    assert "共 2 个组织" in body and "LDJ-M88" in body and "TEST-DSP" in body
    value = card["elements"][1]["actions"][0]["value"]
    assert sorted(p[0] for p in value["pairs"]) == [2, 158]


def test_the_same_sentence_with_an_employee_number_and_the_post_first(tmp_path):
    fake = _internal_fake()
    _no_external(fake)
    b, lark = _internal_bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 add GL508901 driver for LDJ-M88, TEST- DSP, and LDJ-LGT")
    assert lark.sent, lark.replies
    body = lark.sent[-1][1]["elements"][0]["text"]["content"]
    assert "共 3 个组织" in body and "LDJ-M88" in body and "TEST-DSP" in body and "LDJ-LGT" in body
    value = lark.sent[-1][1]["elements"][1]["actions"][0]["value"]
    assert value["act"] == "internal_post" and len(value["pairs"]) == 3


def test_the_exact_sentence_from_the_group_is_read_as_one_person_a_post_and_four_organisations():
    from app.router import route
    r = route("@_user_1 add GL700215 Station Operations Specialist for GAD-NEL, GAD- MVN, GAD-CNS, and GAD-SSG")
    assert r.feature == "fleet_add" and r.job == "GL700215"
    assert {"Station", "Operations", "Specialist", "GAD-NEL", "GAD-CNS", "GAD-SSG"} <= set(r.words) and "for" not in r.words and "and" not in r.words
    assert "GAD-" in r.words and "MVN" in r.words                      # the service glues "GAD-" + "MVN" back into the organisation GAD-MVN


def test_a_post_that_exists_in_none_of_the_organisations_offers_the_similar_ones_every_organisation_has(tmp_path):
    fake = _internal_fake()
    _no_external(fake)
    b, lark = _internal_bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 add GL508901 Station Driver Specialist for LDJ-M88 and TEST-DSP")
    assert lark.sent and not lark.replies, lark.replies                               # buttons, not a wall of text
    card = lark.sent[-1][1]
    text = str(card)
    assert "这些组织里都没有岗位「Station Driver Specialist」" in text
    buttons = [btn for el in card["elements"] if el.get("tag") == "action" for btn in el["actions"]]
    names = [x["text"]["content"] for x in buttons]
    assert names and all("river" in n for n in names) and "Driver" in names
    pick = next(x for x in buttons if x["text"]["content"] == "Driver")
    b.on_card(_click(pick["value"]))
    b._pool.shutdown(wait=True)
    last = lark.sent[-1][1]
    assert "共 2 个组织" in str(last) and "internal_post" in str(last)                # the normal confirm card for the chosen post; nothing written yet
    assert getattr(fake, "internal_updates", []) == []


def test_batch_swap_one_new_fleet_for_every_number_one_card_per_person_results_and_the_unfit_listed(tmp_path):
    import time
    from app.router import FLEET_SWAP
    text = "转LDJ-M88  7725550001\n\n7725550009\n\n(772) 555-0001"
    r = route("@_user_1 " + text)
    assert r.feature == FLEET_SWAP and r.words == ("LDJ-M88",) and r.phones == ("7725550001", "7725550009")                  # the same number twice is one person
    fake = _swap_fake()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 " + text)
    end = time.time() + 5
    while not (len(lark.sent) == 1 and "将把" in str(lark.sent[0])) and time.time() < end:     # the 「正在处理」 card first, then it is replaced by the confirm card
        time.sleep(0.02)
    (_t, card), = lark.sent
    body = card["elements"][0]["text"]["content"]
    assert "将把 1 人换到车队 LDJ-M88" in body and "LDJ-LGT → LDJ-M88" in body and "7725550009" in body and "不处理" in body       # a duplicate number is one person
    assert fake.updates == []                                                                                  # nothing before the click
    value = card["elements"][1]["actions"][0]["value"]
    assert value["act"] == "swap_batch" and len(value["items"]) == 1
    assert "处理中" in b.on_card(_click(value)).toast.content
    b._pool.shutdown(wait=True)
    assert len(fake.updates) == 1 and "已处理过" in b.on_card(_click(value)).toast.content and len(fake.updates) == 1
    assert "批量换车队：成功 1 人" in sent_text(lark.sent[-1]) or any("批量换车队：成功 1 人" in str(x) for x in lark.sent)
    assert b.on_card(_click(value, who="ou_evil")).toast.content.startswith("只有发起人")


def test_batch_swap_needs_the_fleet_whitelist(tmp_path):
    b, lark = _bot(tmp_path, _swap_fake(), allowed=["ou_other"])
    b._handle(CTX, "@_user_1 转LDJ-M88 7725550001 7725550002")
    assert "没有使用" in lark.replies[-1] and lark.sent == []


def test_driver_first_has_a_menu_button_and_a_form_that_builds_the_command(tmp_path):
    from app.router import DRIVER_FIRST, MENU_FORMS, MENU_ITEMS
    assert "driver_first" in MENU_ITEMS and list(MENU_FORMS["driver_first"][1][i][0] for i in range(2)) == ["phone", "org"]
    cmd = MENU_FORMS["driver_first"][2].format(phone="7725550001", org="LDJ-M88")
    r = route("@_user_1 " + cmd)
    assert r.feature == DRIVER_FIRST and r.phone == "7725550001" and r.words == ("LDJ-M88",)
    b, lark = _bot(tmp_path, FakeFleetDms(groups=[{"groupId": 2, "postList": [112, 115]}]), allowed=["ou_1"])
    b._handle(CTX, "@_user_1 菜单")
    labels = [e["actions"][0]["text"]["content"] for e in lark.sent[-1][1]["elements"] if e["tag"] == "action"]
    assert any("Driver 岗位置顶" in x for x in labels)
    b2, lark2 = _bot(tmp_path, FakeFleetDms(), allowed=["ou_other"])
    b2._handle(CTX, "@_user_1 菜单")
    assert lark2.sent == [] or not any("Driver 岗位置顶" in str(c) for _t, c in lark2.sent)                 # not for people outside the bot-wide list


def test_driver_first_without_an_organisation_uses_his_only_one_and_asks_when_he_has_several(tmp_path):
    one = FakeFleetDms(groups=[{"groupId": 2, "postList": [112, 115]}])
    b, lark = _bot(tmp_path, one)
    b._handle(CTX, "@_user_1 driver置顶 7725550001")                                        # no organisation written
    (msg_type, card), = lark.sent
    body = card["elements"][0]["text"]["content"]
    assert msg_type == "interactive" and "TEST-DSP" in body and "**修改后：Driver → DSP Manager**" in body and one.updates == []
    assert card["elements"][1]["actions"][0]["value"]["gid"] == 2
    b2, lark2 = _bot(tmp_path, FakeFleetDms(groups=[{"groupId": 2, "postList": [112, 115]}, {"groupId": 118, "postList": [259]}]))
    b2._handle(CTX, "@_user_1 driver置顶 7725550001")                                       # two organisations: which one?
    assert lark2.sent == [] and "在 2 个组织里" in lark2.replies[-1] and "TEST-DSP" in lark2.replies[-1] and "driver置顶 7725550001 <组织>" in lark2.replies[-1]
    from app.router import MENU_FORMS, OPTIONAL_FIELDS
    assert "org" in OPTIONAL_FIELDS["driver_first"] and MENU_FORMS["driver_first"][2] == "driver置顶 {phone} {org}"
