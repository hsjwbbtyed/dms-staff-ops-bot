import json
import sqlite3

import httpx

from app.bot import StaffOpsBot
from app.config import Config, FeatureCfg
from app.core.audit import Audit
from app.core.dms import DmsClient, StaticTokenProvider, TempWorker
from app.core.outcome import CONFIRM, DONE, DRY, ESCALATE, INVALID, NOOP, NOTFOUND, Ctx, Outcome
from app.features.menu_grant import MenuGrantService
from app.router import GRANT, route
from tests.helpers import FakeLark, sent_text

CTX = Ctx("ou_1", "oc_1", "om_1", private=True)       # 加 / 减菜单权限 only works in a private chat
SYSTEMS = [{"key": 0, "label": "业务系统"}, {"key": 4, "label": "站点PDA"}, {"key": 2, "label": "Hub PDA"}]
# shaped like getTreeList/4 in the HAR; 集包签入 occurs twice
TREE = [
    {"menuId": 16305, "menuName": "站点揽收", "parentId": 0, "menuType": "M", "children": [
        {"menuId": 16306, "menuName": "集包签入", "parentId": 16305, "menuType": "C", "children": []}]},
    {"menuId": 16789, "menuName": "入库", "parentId": 0, "menuType": "M", "children": [
        {"menuId": 16816, "menuName": "集包签入", "parentId": 16789, "menuType": "M", "children": []},
        {"menuId": 16790, "menuName": "站点签入", "parentId": 16789, "menuType": "C", "children": []},
        {"menuId": 16791, "menuName": "到达", "parentId": 16789, "menuType": "M", "children": [
            {"menuId": 16805, "menuName": "一键卸车", "parentId": 16791, "menuType": "C", "children": []}]}]},
]
GROUPS = [{"groupId": 14, "groupName": "DFW01"}, {"groupId": 118, "groupName": "LDJ01"},
          {"groupId": 15, "groupName": "DFW02"}]


def worker(i, groups, status="0", mold="1"):
    return {"userId": 1000 + i, "userIdStr": f"U{i}", "userNo": str(1000 + i), "userName": "周***",
            "groupNames": ",".join(groups), "status": status, "userMold": mold}


class FakeMenuDms:
    def __init__(self, workers=None, fail_for=(), have=None, replace_on_write=False):
        self.workers = workers if workers is not None else [
            worker(1, ["DFW01"]), worker(2, ["DFW01", "AUS01"]), worker(3, ["DFW01"], status="1"),
            worker(4, ["DFW01"], mold="0"), worker(5, ["DFW01"])]
        # userIdStr -> the menu records DMS holds (userBindMenu REPLACES the whole list, as in the real HAR)
        self.items = {k: [{"menuId": m, "userId": 1, "systemType": 4} for m in sorted(v)] for k, v in (have or {}).items()}
        self.fail_for, self.binds, self.searches = set(fail_for), [], []
        self.people = [   # internal staff found by phone: a 正式员工, a 临时工, a 离职, a phone mismatch
            {"idstr": "P1", "no": "2001", "phone": "7725550001", "groups": "DFW01,AUS01", "status": "0", "mold": "0"},
            {"idstr": "P2", "no": "2002", "phone": "7725550002", "groups": "LBB01", "status": "0", "mold": "1"},
            {"idstr": "P3", "no": "2003", "phone": "7725550003", "groups": "LBB01", "status": "1", "mold": "1"},
            {"idstr": "P4", "no": "2004", "phone": "7725550004", "groups": "LBB01", "status": "0", "mold": "1",
             "detail_phone": "9999999999"},
            {"idstr": "P5", "no": "2005", "phone": "7725550005", "groups": "X", "status": "0", "mold": "1"},
            {"idstr": "P6", "no": "2006", "phone": "202610250001", "groups": "LBB01", "status": "0", "mold": "1"},     # a labour worker: 12 digits
            {"idstr": "P6", "no": "2006", "phone": "7725550005", "groups": "Y", "status": "0", "mold": "1"},
            {"idstr": "P7", "no": "700001", "phone": "7725550007", "groups": "Z", "status": "0", "mold": "0"}]

    def handler(self, req: httpx.Request):
        path = req.url.path
        ok = lambda data: httpx.Response(200, json={"code": 200, "data": data})  # noqa: E731
        if path.endswith("/getActiveAuthGroupDropBox"):
            return ok(GROUPS)
        if path.endswith("/getMenuSystemType"):
            return ok(SYSTEMS)
        if "/getTreeList/" in path:
            return ok(TREE if path.endswith("/4") else [])
        body = json.loads(req.content) if req.content else {}
        if path.endswith("/internalStaffUserPage/desensitize") and (body.get("jobNumber") or body.get("userNo")):
            key, val = ("jobNumber", body["jobNumber"]) if body.get("jobNumber") else ("userNo", body["userNo"])
            rows = [{"userIdStr": u["idstr"], "userNo": u["no"], "jobNumber": "GL" + u["no"], "userName": "李**",
                     "groupNames": u["groups"], "status": u["status"], "userMold": u["mold"], "userId": int(u["no"])}
                    for u in self.people if ("GL" + u["no"] if key == "jobNumber" else u["no"]) == val]
            return ok({"records": rows, "total": len(rows)})
        if path.endswith("/internalStaffUserPage/desensitize") and body.get("phoneNumber"):
            rows = [{"userIdStr": u["idstr"], "userNo": u["no"], "userName": "李**", "groupNames": u["groups"],
                     "status": u["status"], "userMold": u["mold"], "userId": int(u["no"])}
                    for u in self.people if u["phone"] == body["phoneNumber"]]
            return ok({"records": rows, "total": len(rows)})
        if path.endswith("/getUserDetail"):
            u = next((u for u in self.people if u["idstr"] == body["userIdStr"]), None)
            if u is not None:
                return ok({"userName": f"李{u['no']}", "phoneNumber": u.get("detail_phone", u["phone"]),
                           "status": u["status"]})
            w = next(w for w in self.workers if w["userIdStr"] == body["userIdStr"])      # a site-mode worker
            return ok({"userName": f"姓名{w['userIdStr']}", "phoneNumber": f"77200{int(w['userNo']):05d}",
                       "status": w["status"], "userMold": w["userMold"]})
        if path.endswith("/internalStaffUserPage/desensitize"):
            self.searches.append(body)
            assert body["userType"] == "00" and body["userMold"] == "1" and body["groupId"] == 14
            rows = [w for w in self.workers if "DFW01" in w["groupNames"].split(",")]
            size, page = body["pageSize"], body["pageNum"]
            return ok({"records": rows[(page - 1) * size: page * size], "total": len(rows)})
        if path.endswith("/getUserBindMenu"):
            return ok([dict(i, id=n) for n, i in enumerate(self.items.get(body["userIdStr"], []))])
        if path.endswith("/userBindMenu"):
            if body["userIdStr"] in self.fail_for:
                return httpx.Response(200, json={"code": 500, "msg": "boom", "data": None})
            self.binds.append(body)
            self.items[body["userIdStr"]] = [dict(i) for i in body["list"]]
            return ok(None)
        return httpx.Response(404)

    @property
    def have(self):
        return {k: {i["menuId"] for i in v} for k, v in self.items.items()}

    def client(self):
        return DmsClient("https://x/prod-api", "tag", StaticTokenProvider("t"),
                         transport=httpx.MockTransport(self.handler))


def svc(tmp_path, fake, dry=False):
    return MenuGrantService(fake.client(), Audit(str(tmp_path / "a.db")), dry), tmp_path / "a.db"


def events(db):
    return [r[0] for r in sqlite3.connect(db).execute("select event from audit order by id")]


def test_router_parses_grant():
    r = route("@_user_1 加权限 DFW01 站点PDA 站点签入")
    assert (r.feature, r.site, r.rest, r.dry, r.phone) == (GRANT, "DFW01", "站点PDA 站点签入", False, None)
    r = route("@_user_1 加权限 dfw01 Hub PDA 入库/站点签入 dry")
    assert (r.site, r.rest, r.dry) == ("dfw01", "Hub PDA 入库/站点签入", True)
    assert route("@_user_1 加权限").site == ""
    assert route("@_user_1 重置 7725550001").feature != GRANT       # other features untouched


def test_prepare_splits_single_and_multi_and_ignores_left_and_regular(tmp_path):
    s, _ = svc(tmp_path, FakeMenuDms())
    out, plan = s.prepare("dfw01", "站点PDA 站点签入", CTX)
    assert out.kind == CONFIRM and plan
    assert [w.user_no for w in plan.single] == ["1001", "1005"]
    assert [w.user_no for w in plan.multi] == ["1002"]             # also in AUS01 -> listed only
    assert plan.left == 1                                          # 离职 skipped; 正式员工 never returned
    # node + ancestor, child first with parentNode, parent without it (exactly the HAR body)
    assert plan.target.entries == ((16790, 16789), (16789, None))


def test_menu_path_system_with_space_and_ambiguity(tmp_path):
    s, _ = svc(tmp_path, FakeMenuDms())
    out, _ = s.prepare("DFW01", "站点PDA 集包签入", CTX)
    assert out.kind == INVALID and "入库/集包签入" in out.text and "站点揽收/集包签入" in out.text
    out, plan = s.prepare("DFW01", "站点PDA 站点揽收/集包签入", CTX)
    assert plan.target.entries == ((16306, 16305), (16305, None))
    out, plan = s.prepare("DFW01", "站点PDA 到达", CTX)             # a folder takes its sub-menus too
    assert plan.target.entries == ((16791, 16789), (16805, 16791), (16789, None))
    assert s.prepare("DFW01", "Hub PDA 站点签入", CTX)[0].kind == NOTFOUND    # system with a space resolves
    assert s.prepare("NOPE01", "站点PDA 站点签入", CTX)[0].kind == NOTFOUND
    assert s.prepare("DFW01", "没有的系统 站点签入", CTX)[0].kind == INVALID
    assert s.prepare("", "", CTX)[0].kind == INVALID


def test_execute_appends_only_to_single_site_workers(tmp_path):
    fake = FakeMenuDms()
    s, db = svc(tmp_path, fake)
    out = s.execute(14, 4, 16790, False, CTX)
    assert out.kind == DONE and "已新增 2 人" in out.text and "1002" in out.text      # multi-site listed
    assert [b["userIdStr"] for b in fake.binds] == ["U1", "U5"]
    assert fake.binds[0] == {"list": [{"menuId": 16790, "userId": 1001, "systemType": 4, "parentNode": 16789},
                                      {"menuId": 16789, "userId": 1001, "systemType": 4}], "userIdStr": "U1"}
    assert events(db).count("attempt") == 2 and events(db).count("ok") == 2 and events(db)[-1] == "summary"


def test_execute_skips_people_who_already_have_it(tmp_path):
    fake = FakeMenuDms(have={"U1": {16790, 16789}})
    out = svc(tmp_path, fake)[0].execute(14, 4, 16790, False, CTX)
    assert out.kind == DONE and "已新增 1 人，1 人本来就有该权限，已跳过" in out.text and len(fake.binds) == 1
    out = svc(tmp_path, fake)[0].execute(14, 4, 16790, False, CTX)       # run again: nothing left to do
    assert out.kind == NOOP and len(fake.binds) == 1


def test_dry_run_never_writes(tmp_path):
    for global_dry, force in [(True, False), (False, True)]:
        fake = FakeMenuDms()
        out = svc(tmp_path, fake, dry=global_dry)[0].execute(14, 4, 16790, force, CTX)
        assert out.kind == DRY and fake.binds == [] and "将新增 2 人" in out.text


def test_failure_is_reported_others_continue_and_owner_escalated(tmp_path):
    fake = FakeMenuDms(fail_for={"U1"})
    out = svc(tmp_path, fake)[0].execute(14, 4, 16790, False, CTX)
    assert out.kind == ESCALATE and "失败 1 人" in out.text and "1001" in out.text
    assert [b["userIdStr"] for b in fake.binds] == ["U5"]


def test_pagination_collects_every_page(tmp_path):
    many = [worker(i, ["DFW01"]) for i in range(1, 121)]
    fake = FakeMenuDms(workers=many)
    _, plan = svc(tmp_path, fake)[0].prepare("DFW01", "站点PDA 站点签入", CTX)
    assert len(plan.single) == 120 and len(fake.searches) == 3


def test_too_many_targets_refused(tmp_path):
    fake = FakeMenuDms(workers=[worker(i, ["DFW01"]) for i in range(1, 260)])
    out, plan = svc(tmp_path, fake)[0].prepare("DFW01", "站点PDA 站点签入", CTX)
    assert out.kind == INVALID and plan is None


def _bot(tmp_path, fake, dry=False):
    cfg = Config(grant=FeatureCfg(True, dry, ["oc_1"], ["ou_1"]))
    lark = FakeLark()
    return StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "b.db")), lark), lark


def test_bot_flow_card_then_confirm_then_wrong_person(tmp_path):
    fake = FakeMenuDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 加权限 DFW01 站点PDA 站点签入")
    (msg_type, card), = lark.sent
    assert msg_type == "interactive" and fake.binds == []                # nothing before the click
    assert "多站点临时工 1 人" in card["elements"][0]["text"]["content"]
    value = card["elements"][1]["actions"][0]["value"]
    assert value["act"] == "grant" and value["gid"] == 14 and value["mid"] == 16790
    b._do_grant("oc_1", "card1", "ou_1", value)
    assert len(fake.binds) == 2 and "已新增 2 人" in sent_text(lark.sent[-1]) and lark.owner == []


def test_bot_grant_whitelist_and_help(tmp_path):
    fake = FakeMenuDms()
    b, lark = _bot(tmp_path, fake)
    b.cfg.grant.allowed_chat_ids[:] = ["oc_other"]
    b._handle(CTX, "@_user_1 加权限 DFW01 站点PDA 站点签入")
    assert "未开通" in lark.replies[0] and lark.sent == []
    b.cfg.grant.allowed_chat_ids[:] = ["oc_1"]
    b._handle(Ctx("ou_1", "oc_1", "om_2"), "@_user_1 加权限")                                  # in a group: usage hidden
    assert "格式" not in lark.replies[-1] and "加权限" not in lark.replies[-1]
    b._handle(Ctx("ou_1", "oc_1", "om_2b", private=True), "@_user_1 加权限")                   # in a DM: the usage line
    assert lark.sent[-1][0] == "interactive" and "菜单权限：加 / 减" in str(lark.sent[-1][1])     # a bare 加权限 in a DM opens its form


def _click(value, who="ou_1", chat="oc_1", card="cardX"):
    from types import SimpleNamespace as NS
    return NS(event=NS(action=NS(value=value), operator=NS(open_id=who),
                       context=NS(open_chat_id=chat, open_message_id=card)))


def test_card_click_only_requester_only_once_and_whitelist(tmp_path):
    fake = FakeMenuDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 加权限 DFW01 站点PDA 站点签入")
    value = lark.sent[0][1]["elements"][1]["actions"][0]["value"]

    def toast(resp):
        return resp.toast.content if hasattr(resp, "toast") else resp.__dict__

    assert "只有发起人" in toast(b.on_card(_click(value, who="ou_evil")))
    b.cfg.grant.allowed_chat_ids[:] = ["oc_other"]
    assert "未开通" in toast(b.on_card(_click(value)))
    b.cfg.grant.allowed_chat_ids[:] = ["oc_1"]
    assert fake.binds == []
    assert "处理中" in toast(b.on_card(_click(value)))
    b._pool.shutdown(wait=True)
    assert len(fake.binds) == 2
    assert "已处理过" in toast(b.on_card(_click(value)))          # double click is a no-op
    assert len(fake.binds) == 2


def test_bot_wide_allowlist_blocks_grant_message_and_click(tmp_path):
    fake = FakeMenuDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 加权限 DFW01 站点PDA 站点签入")
    value = lark.sent[0][1]["elements"][1]["actions"][0]["value"]
    b.cfg = Config(grant=b.cfg.grant, bot_allowed_open_ids=["ou_other"])       # ou_1 is no longer allowed
    b._handle(Ctx("ou_1", "oc_1", "om_9"), "@_user_1 加权限 DFW01 站点PDA 站点签入")
    assert len(lark.sent) == 1 and "没有使用" in lark.replies[-1]
    resp = b.on_card(_click(value))
    b._pool.shutdown(wait=True)
    assert "没有使用" in resp.toast.content and fake.binds == []


PHONES = ("7725550001", "7725550002", "7725550003", "7725550004", "7725550005", "7725550009", "123")


def test_router_parses_phone_list():
    # separators: space / comma / Chinese comma; dashes inside a number are fine; duplicates are dropped
    r = route("@_user_1 加权限 站点PDA 站点签入 7725550001, 772-555-0002，7725550003 7725550001")
    assert (r.feature, r.site, r.rest) == (GRANT, "", "站点PDA 站点签入")
    assert r.phones == ("7725550001", "7725550002", "7725550003")
    r = route("@_user_1 加权限 站点PDA 站点签入 7725550001 7725550002 17725550003 7725550003 dry")
    assert (r.site, r.rest, r.dry) == ("", "站点PDA 站点签入", True)
    assert r.phones == ("7725550001", "7725550002", "7725550003")
    r = route("@_user_1 加权限 Hub PDA 入库/站点签入 (772)-555-0001")
    assert r.phones == ("7725550001",) and r.rest == "Hub PDA 入库/站点签入"
    assert route("@_user_1 加权限 DFW01 站点PDA 站点签入").phones == ()       # site mode unchanged


def test_phone_mode_classifies_every_number(tmp_path):
    s, _ = svc(tmp_path, FakeMenuDms())
    out, plan = s.prepare("", "站点PDA 站点签入", CTX, phones=PHONES)
    assert out.kind == CONFIRM and plan.target.group is None
    assert [w.user_no for w in plan.single] == ["2001", "2002"]       # 正式员工 is allowed when named by phone
    assert [w.mold for w in plan.single] == ["0", "1"]
    text = " | ".join(plan.problems)
    for needle in ("7725550003：已离职", "7725550004：详情里的手机号与查询不一致", "7725550005：匹配到 2 个员工",
                   "7725550009：内部员工里查不到", "123：内部员工里查不到"):
        assert needle in text, needle


def test_phone_mode_execute_writes_only_verified_people_and_reports_rest(tmp_path):
    fake = FakeMenuDms()
    s, db = svc(tmp_path, fake)
    out = s.execute(None, 4, 16790, False, CTX, PHONES)
    assert out.kind == DONE and "已新增 2 人" in out.text and "5 个号码未处理" in out.text
    assert sorted(b["userIdStr"] for b in fake.binds) == ["P1", "P2"]                     # written a few at a time: any order
    assert next(b for b in fake.binds if b["userIdStr"] == "P1")["list"][0] == {"menuId": 16790, "userId": 2001, "systemType": 4, "parentNode": 16789}
    assert fake.searches == []                       # never went through the site/group search
    rows = sqlite3.connect(db).execute("select phone_masked from audit where event='ok'").fetchall()
    assert sorted(rows) == [("772***0001",), ("772***0002",)]


def test_phone_mode_nobody_valid_and_too_many(tmp_path):
    s, _ = svc(tmp_path, FakeMenuDms())
    out, plan = s.prepare("", "站点PDA 站点签入", CTX, phones=("7725550009",))
    assert out.kind == NOTFOUND and plan is None and "查不到" in out.text
    out, _ = s.prepare("", "站点PDA 站点签入", CTX, phones=tuple(f"77255{i:05d}" for i in range(51)))
    assert out.kind == INVALID and "最多 50" in out.text
    assert s.prepare("", "", CTX, phones=("7725550001",))[0].kind == INVALID      # no menu given


def test_bot_phone_flow_card_and_click(tmp_path):
    fake = FakeMenuDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 加权限 站点PDA 站点签入 7725550001 7725550002 7725550009")
    (msg_type, card), = lark.sent
    body = card["elements"][0]["text"]["content"]
    assert msg_type == "interactive" and fake.binds == [] and "给谁加权限" in body and "未处理" in body
    value = card["elements"][1]["actions"][0]["value"]
    assert value["gid"] is None and value["phones"] == ["7725550001", "7725550002", "7725550009"]
    assert "处理中" in b.on_card(_click(value)).toast.content
    b._pool.shutdown(wait=True)
    assert [x["userIdStr"] for x in fake.binds] == ["P1", "P2"]
    assert b.on_card(_click(value, who="ou_evil")).toast.content.startswith("只有发起人")


def test_result_lists_each_persons_current_menus_by_name(tmp_path):
    fake = FakeMenuDms(have={"U1": {16305}})                                        # U1 already has an unrelated menu
    out = svc(tmp_path, fake)[0].execute(14, 4, 16790, False, CTX)
    assert out.kind == DONE and "目前的菜单权限：" in out.text
    assert "· 1001 姓名U1：站点PDA（3 项）站点揽收、入库、入库/站点签入" in out.text          # real names, not 周***
    assert "· 1005 姓名U5：站点PDA（2 项）入库、入库/站点签入" in out.text


def test_current_menus_count_other_systems_and_big_batches_show_counts_only(tmp_path):
    fake = FakeMenuDms(have={"U1": {99999}})                                        # an id that is not in 站点PDA's tree
    out = svc(tmp_path, fake)[0].execute(14, 4, 16790, False, CTX)
    assert "其他系统 1 项" in out.text
    many = [worker(i, ["DFW01"]) for i in range(1, 9)]
    out = svc(tmp_path, FakeMenuDms(workers=many))[0].execute(14, 4, 16790, False, CTX)
    assert "只显示数量" in out.text and "共 2 项菜单权限（站点PDA 2 项，其他系统 0 项）" in out.text
    assert "入库/站点签入" not in out.text.split("目前的菜单权限")[1]


def test_dry_run_and_phone_mode_current_menus(tmp_path):
    out = svc(tmp_path, FakeMenuDms(), dry=True)[0].execute(14, 4, 16790, False, CTX)
    assert out.kind == DRY and "目前的菜单权限" not in out.text
    out = svc(tmp_path, FakeMenuDms())[0].execute(None, 4, 16790, False, CTX, PHONES)
    assert "· 2001 李2001" in out.text and "站点PDA（2 项）入库、入库/站点签入" in out.text


def test_a_bare_add_that_names_a_menu_system_runs_the_menu_feature(tmp_path):
    from app.router import FLEET as FLEET_F, GRANT as GRANT_F, route as route_
    b, lark = _bot(tmp_path, FakeMenuDms())
    r = b._reroute(route_("@_user_1 add DFW01 站点PDA 站点签入"))
    assert r.feature == GRANT_F and r.words == ("DFW01", "站点PDA", "站点签入") and not r.phones
    r = b._reroute(route_("@_user_1 add 7725550001 7725550002 站点PDA 站点签入"))
    assert r.feature == GRANT_F and r.phones == ("7725550001", "7725550002")
    r = b._reroute(route_("@_user_1 添加 7725550001 LDJ-M88 driver"))                   # roles stay roles
    assert r.feature == FLEET_F


def test_menu_without_system_and_employee_numbers(tmp_path):
    """加权限 <菜单名> <手机号或工号>: no menu system, no site."""
    fake = FakeMenuDms()
    s, _ = svc(tmp_path, fake)
    out, plan = s.prepare("", "站点签入", CTX, phones=("7725550002",))                 # unique name, found in 站点PDA
    assert out.kind == CONFIRM and plan.target.system_label == "站点PDA" and [w.user_no for w in plan.single] == ["2002"]
    out, plan = s.prepare("", "一键卸", CTX, phones=("7725550002",))                   # a part of a name, still one menu: the card shows it
    assert out.kind == CONFIRM and plan.target.menu_id == 16805 and fake.binds == []
    out, _ = s.prepare("", "集包签入", CTX, phones=("7725550002",))                    # two menus of that name: say which
    assert out.kind == INVALID and "站点PDA / 入库/集包签入" in out.text and "站点揽收/集包签入" in out.text
    assert s.prepare("", "没有这个菜单", CTX, phones=("7725550002",))[0].kind == INVALID
    out, plan = s.prepare("", "站点签入", CTX, phones=("GL2002", "700001", "GL999999", "7725550002"))   # numbers: GL, bare, unknown
    assert out.kind == CONFIRM
    assert sorted(w.user_no for w in plan.single) == ["2002", "700001"] and any("GL999999" in p for p in plan.problems)


def test_router_and_bot_menu_by_name_and_employee_number(tmp_path):
    r = route("@_user_1 加权限 站点签入 GL2002 7725550002")
    assert r.feature == GRANT and r.phones == ("GL2002", "7725550002") and r.words == ("站点签入",)
    fake = FakeMenuDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 加权限 站点签入 7725550002")                                # stays 加权限, not routed to roles
    (msg_type, card), = lark.sent
    assert msg_type == "interactive" and fake.binds == []
    assert "站点签入" in card["elements"][0]["text"]["content"]


def test_add_menu_keyword_in_every_spelling():
    for t in ("@_user_1 add menu 站点签入 7725550001", "@_user_1 Add Menu 站点签入 7725550001", "@_user_1 add menus 站点签入 7725550001",
              "@_user_1 addmenu 站点签入 7725550001", "@_user_1 add-menu 站点签入 7725550001", "@_user_1 add_menu 站点签入 7725550001"):
        r = route(t)
        assert r.feature == GRANT and r.phones == ("7725550001",) and r.words == ("站点签入",), t
    assert route("@_user_1 add 7725550001 LDJ-M88 driver").feature != GRANT              # roles stay roles


def test_a_long_made_up_number_is_a_person_not_part_of_the_menu_name(tmp_path):
    """`add menu 20250000001 dfw01 站点pda 站点签入`: the number is the person (no site, no 10-digit rule)."""
    r = route("@_user_1 add menu 20250000001 dfw01 站点pda 站点签入")
    assert r.feature == GRANT and r.phones == ("20250000001",) and r.words == ("dfw01", "站点pda", "站点签入")
    fake = FakeMenuDms()
    fake.people.append({"idstr": "P9", "no": "2009", "phone": "20250000001", "groups": "LBB01", "status": "0", "mold": "1"})
    s, _ = svc(tmp_path, fake)
    out, plan = s.prepare("", "站点PDA 站点签入", CTX, phones=r.phones)
    assert out.kind == CONFIRM and [w.user_no for w in plan.single] == ["2009"]
    # several people, one menu, one command (long and short numbers, an employee number, commas)
    r = route("@_user_1 加权限 站点pda 站点签入 20250000001, 7725550002 GL2002")
    assert r.phones == ("20250000001", "7725550002", "GL2002")
    out, plan = s.prepare("", "站点PDA 站点签入", CTX, phones=r.phones)
    assert out.kind == CONFIRM and sorted(w.user_no for w in plan.single) == ["2002", "2009"]
    assert len(plan.problems) == 1 and "GL2002" in plan.problems[0] and "同一个人" in plan.problems[0]   # same person twice


def test_a_site_word_next_to_phone_numbers_is_ignored(tmp_path):
    """People carry their own 所属组织 and menu grants are global, so `add menu <号码> DFW01 站点PDA 站点签入` works."""
    fake = FakeMenuDms()
    s, _ = svc(tmp_path, fake)
    for words in (("DFW01", "站点PDA", "站点签入"), ("dfw01", "站点pda", "站点签入"), ("站点PDA", "站点签入", "DFW01"),
                  ("站点PDA", "站点签入")):
        out, plan = s.prepare_words(words, CTX, False, ("7725550002",))
        assert out.kind == CONFIRM and plan.target.menu_id == 16790 and [w.user_no for w in plan.single] == ["2002"], words


def test_menu_not_spelled_level_by_level_is_found_by_looking_through_the_tree(tmp_path):
    """`问题件导出` = 问题件工作台 / 导出 (the levels in between are not typed)."""
    fake = FakeMenuDms()
    s, _ = svc(tmp_path, fake)
    P = ("7725550002",)
    out, plan = s.prepare("", "站点PDA 入库集包", CTX, phones=P)                         # 入库 + 集包(签入): two pieces, two levels
    assert out.kind == CONFIRM and plan.target.menu_id == 16816 and plan.target.menu_path == "入库/集包签入"
    out, plan = s.prepare("", "站点PDA 到达卸车", CTX, phones=P)                         # a part of each name
    assert out.kind == CONFIRM and plan.target.menu_id == 16805
    out, plan = s.prepare("", "站点PDA 入库 站点签入", CTX, phones=P)                    # spaces never matter
    assert out.kind == CONFIRM and plan.target.menu_id == 16790
    out, _ = s.prepare("", "站点PDA 集包", CTX, phones=P)                               # two menus fit: list, grant nothing
    assert out.kind == INVALID and "没有授权" in out.text and "入库/集包签入" in out.text and "站点揽收/集包签入" in out.text
    out, _ = s.prepare("", "站点PDA 卸车入库", CTX, phones=P)                           # order matters: parent first, child last
    assert out.kind == NOTFOUND
    assert fake.binds == []
    # no system named: the same search runs across every system
    out, plan = s.prepare("", "入库集包", CTX, phones=P)
    assert out.kind == CONFIRM and plan.target.menu_id == 16816


def test_phones_plus_a_menu_name_need_no_site_and_no_system(tmp_path):
    from app.features.menu_grant import USAGE
    fake = FakeMenuDms()
    s, _ = svc(tmp_path, fake)
    out, plan = s.prepare_words(("入库集包",), CTX, phones=("7725550002",))            # no site, no system, partial menu name
    assert out.kind == CONFIRM and plan.target.menu_id == 16816 and plan.target.group is None
    out, plan = s.prepare_words(("DFW01", "入库集包"), CTX, phones=("7725550002",))    # a stray site word is ignored
    assert out.kind == CONFIRM and plan.target.menu_id == 16816
    assert "不用写菜单系统" in USAGE and "不用写站点" in USAGE and "全局" in USAGE
    assert fake.binds == []


def test_several_matching_menus_become_a_choice_card_and_a_tap_goes_to_the_confirm_card(tmp_path):
    fake = FakeMenuDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 add menu 集包 7725550002")                      # 站点PDA has two menus called 集包签入
    (msg_type, card), = lark.sent
    assert msg_type == "interactive" and card["header"]["title"]["content"] == "要开哪个菜单？" and fake.binds == []
    btns = [e["actions"][0] for e in card["elements"] if e["tag"] == "action"]
    assert len(btns) == 2 and {x["text"]["content"] for x in btns} == {"站点PDA / 入库/集包签入", "站点PDA / 站点揽收/集包签入"}
    v = btns[0]["value"]
    assert v["act"] == "grant_pick" and v["phones"] == ["7725550002"] and v["requester"] == "ou_1"
    assert b.on_card(_click(v, who="ou_evil")).toast.content.startswith("只有发起人")
    assert "处理中" in b.on_card(_click(v)).toast.content
    b._pool.shutdown(wait=True)
    assert fake.binds == []                                                    # a tap only opens the usual confirm card
    (_t, confirm) = lark.sent[1]
    text = confirm["elements"][0]["text"]["content"]
    assert btns[0]["text"]["content"].split(" / ", 1)[1] in text
    cv = confirm["elements"][1]["actions"][0]["value"]
    assert cv["act"] == "grant" and cv["mid"] == v["mid"]
    assert "已处理过" in b.on_card(_click(v)).toast.content                       # one tap per card


def test_choice_card_respects_access_and_gone_menus_and_big_lists_stay_text(tmp_path):
    fake = FakeMenuDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 add menu 集包 7725550002")
    v = dict(lark.sent[0][1]["elements"][1]["actions"][0]["value"])
    assert b.on_card(_click(v, chat="oc_other")).toast.type == "error"          # chat not whitelisted for 加权限
    s, _ = svc(tmp_path, fake)
    out, plan = s.prepare("", "", CTX, phones=("7725550002",), picked=(4, 999999))   # menu vanished from the tree
    assert out.kind == NOTFOUND and plan is None
    out, plan = s.prepare("", "集包", CTX, phones=("7725550002",))
    assert out.kind == INVALID and len(out.options) == 2 and "没有授权" in out.text


def test_grant_and_create_menu_buttons_open_forms_that_run_the_normal_commands(tmp_path):
    from types import SimpleNamespace as NS
    fake = FakeMenuDms()
    cfg = Config(grant=FeatureCfg(True, False, ["oc_1"], ["ou_1"]), create=FeatureCfg(True, False, ["oc_1"], []),
                 bot_allowed_open_ids=["ou_1"], reset_it_open_ids=["ou_1"])
    lark = FakeLark()
    b = StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "f.db")), lark)
    seen = []
    b._handle = lambda ctx, text: seen.append(text)
    for key, form, want in (
            ("grant", {"op": "加权限", "phones": "7725550001，7725550002、700001", "menu": " 路区集包 "}, "加权限 7725550001 7725550002 700001 路区集包"),
            ("grant", {"op": "减权限", "phones": "7725550001", "menu": "路区集包"}, "减权限 7725550001 路区集包"),
            ("create", {"org": "TAL-AMG", "post": "DSP Sorter", "dept": "NE Team", "phones": "7725550001, 7725550002",
                        "email": "a@gmail.com"}, "创建 TAL-AMG DSP Sorter NE Team 7725550001 7725550002 a@gmail.com")):
        v = {"act": "menu_form", "requester": "ou_1", "key": key, "private": True}
        assert b.on_card(NS(event=NS(action=NS(value=v, form_value=form), operator=NS(open_id="ou_1"),
                                     context=NS(open_chat_id="oc_1", open_message_id="c")))).toast.type == "info"
        b._pool.shutdown(wait=True)
        b._pool = __import__("concurrent.futures").futures.ThreadPoolExecutor(max_workers=2)
        assert seen[-1] == want
    from app.router import MENU_FORMS
    assert {"grant", "create"} <= set(MENU_FORMS)


def test_numbers_of_any_length_are_read_and_looked_up_by_phone_then_employee_number(tmp_path):
    from app.router import route, GRANT
    r = route("加权限 551234567 88001 123456789012 7725550001 入库集包")
    assert r.feature == GRANT and r.phones == ("551234567", "88001", "123456789012", "7725550001") and r.words == ("入库集包",)
    fake = FakeMenuDms()
    fake.people += [{"idstr": "P8", "no": "8101", "phone": "551234567", "groups": "Z", "status": "0", "mold": "1"},      # a 9-digit phone
                    {"idstr": "P9", "no": "88001", "phone": "7725550099", "groups": "Z", "status": "0", "mold": "1"}]   # a 5-digit userNo
    s, _ = svc(tmp_path, fake)
    out, plan = s.prepare("", "站点PDA 站点签入", CTX, phones=("551234567", "88001", "5559999999", "12"))
    assert out.kind == CONFIRM
    assert [w.user_id_str for w in plan.single] == ["P8", "P9"]
    assert any("5559999999" in p and "手机号、员工工号都试过" in p for p in plan.problems)
    assert any(p.startswith("12：") and "查不到" in p for p in plan.problems)          # too short to be a phone: still looked up as typed
    assert fake.binds == []


def test_a_piece_of_a_system_name_picks_the_system_and_the_menu_is_searched_level_by_level_inside_it(tmp_path):
    from app.router import route, GRANT
    fake = FakeMenuDms()
    s, _ = svc(tmp_path, fake)
    P = ("7725550002",)
    for words in (("站点", "入库集包"), ("入库集包", "站点"), ("pda",)[:0] + ("站点PDA", "入库集包")):    # piece, any order, full name
        out, plan = s.prepare_words(words, CTX, phones=P)
        assert out.kind == CONFIRM and plan.target.menu_id == 16816 and plan.target.system_label == "站点PDA", words
    assert s.names_menu_system("站点 入库集包", fuzzy=True) and not s.names_menu_system("站点 入库集包")
    assert not s.names_menu_system("PDA 入库集包", fuzzy=True)                    # fits several systems: never a hint
    # the word taken for a system was really part of the menu: fall back to searching every system
    out, plan = s.prepare_words(("站点", "到达卸车"), CTX, phones=P)
    assert out.kind == CONFIRM and plan.target.menu_id == 16805
    assert fake.binds == []
    # through the bot: 加权限 <号码> <系统的一部分> <菜单> stays the menu feature (not 添加岗位)
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 加权限 7725550002 站点 入库集包")
    (_t, card), = lark.sent
    assert card["header"]["title"]["content"] == "批量加菜单权限" and "入库/集包签入" in card["elements"][0]["text"]["content"]


def test_owner_private_chat_needs_no_group_whitelist_but_others_still_do(tmp_path):
    cfg = Config(create=FeatureCfg(True, False, [], []), owner_open_id="ou_own", bot_allowed_open_ids=["ou_own", "ou_it"])
    b = StaffOpsBot(cfg, FakeMenuDms().client(), Audit(str(tmp_path / "o.db")), FakeLark())
    assert "尚未配置" in b._access(cfg.create, "oc_dm", "ou_own", "create")        # DM not yet seen: unknown chat
    b._owner_dms.add("oc_dm")
    assert b._access(cfg.create, "oc_dm", "ou_own", "create") is None
    assert b._access(cfg.create, "oc_dm", "ou_it", "create")                       # someone else, same chat id: still denied
    assert b._access(cfg.create, "oc_group", "ou_own", "create")                   # and a group stays whitelist-only



def test_a_name_that_does_not_match_sends_the_card_back_with_the_other_fields_kept(tmp_path):
    from types import SimpleNamespace as NS
    cfg = Config(create=FeatureCfg(True, False, ["oc_1"], []), bot_allowed_open_ids=["ou_1"])
    lark = FakeLark()
    c = FakeMenuDms().client()
    c.dept_paths_cached = lambda: [(86, "NE Team", "NE Team")]
    b = StaffOpsBot(cfg, c, Audit(str(tmp_path / "d.db")), lark)
    seen = []
    b._handle = lambda ctx, text: seen.append(text)
    b.create.prepare_form = lambda *a, **k: (Outcome(NOTFOUND, "没有找到组织/车队「TAL-XX」。 你是不是想写：TAL-AMG？"), None)
    b._create_from_form("oc_1", "m", "ou_1", True, {"name": "John Smith", "phone": "7725550001", "email": "a@gmail.com", "country": "CA",
                                                    "dept": "86", "org": "TAL-XX", "post": "sorter"})
    assert seen == []                                                          # nothing was handed on
    els = lark.sent[-1][1]["elements"][0]["elements"]
    kept = {e["name"]: e.get("default_value") or e.get("initial_option") for e in els if "name" in e and e["name"] not in ("submit", "dept_text")}
    assert kept == {"name": "John Smith", "phone": "7725550001", "email": "a@gmail.com", "country": "CA",
                    "dept": "86", "org": "TAL-XX", "post": "sorter"}
    assert "你是不是想写：TAL-AMG" in lark.sent[-1][1]["elements"][1]["elements"][0]["content"]


def test_the_department_dropdown_is_exactly_the_six_regions_whatever_the_account_can_see(tmp_path):
    cfg = Config(create=FeatureCfg(True, False, ["oc_1"], []), bot_allowed_open_ids=["ou_1"])
    lark = FakeLark()
    c = FakeMenuDms().client()
    # as the bot's own DMS account sees the tree: only IT Support and NE Team (+ NE's stations and their "… Sorting Management")
    c.dept_paths_cached = lambda: [(1, "IT Support", "IT Support"), (86, "NE Team", "NE Team"), (3, "JFK", "NE Team / JFK"),
                                   (4, "JFK Sorting Management", "NE Team / JFK / JFK Sorting Management")]
    b = StaffOpsBot(cfg, c, Audit(str(tmp_path / "d.db")), lark)
    b._send_create_form("oc_1", "m", "ou_1", True)
    els = lark.sent[-1][1]["elements"][0]["elements"]
    pick = next(e for e in els if e.get("name") == "dept")
    labels = [o["text"]["content"] for o in pick["options"]]
    assert pick["tag"] == "select_static" and pick["required"] is False
    assert labels == ["NE Team", "FL Team", "GL Team", "WE Team", "MS Team", "TX Team"]                 # all six, no IT Support, no station, no Sorting Management
    assert [o["value"] for o in pick["options"]] == ["86", "89", "85", "84", "88", "87"]               # the live id when seen, the HAR id otherwise
    typed = next(e for e in els if e.get("name") == "dept_text")
    assert typed["tag"] == "input" and typed["required"] is False                                       # anything deeper is typed
    lark.send = lambda *a, **k: False
    b._send_create_form("oc_1", "m", "ou_1", True)
    assert "卡片没能发出来" in lark.replies[-1]


def test_the_region_departments_are_always_resolvable_even_when_the_account_does_not_list_them():
    import httpx
    from app.core.dms import DmsClient, StaticTokenProvider
    tree = {"code": 200, "data": [{"deptId": 1, "deptName": "IT Support", "children": []}, {"deptId": 86, "deptName": "NE Team", "children": [
        {"deptId": 5, "deptName": "JFK", "children": []}]}]}
    c = DmsClient("https://x/prod-api", "t", StaticTokenProvider("t"), transport=httpx.MockTransport(lambda r: httpx.Response(200, json=tree)))
    names = {n: i for i, n in c.departments()}
    assert names["WE Team"] == 84 and names["MS Team"] == 88 and names["TX Team"] == 87 and names["FL Team"] == 89 and names["GL Team"] == 85
    assert names["NE Team"] == 86 and [x for _i, x in c.departments()].count("NE Team") == 1                # never listed twice
    assert any(p[1] == "WE Team" and p[2] == "WE Team" for p in c.dept_paths())


def test_a_typed_department_wins_over_the_dropdown_and_one_of_them_is_required(tmp_path):
    cfg = Config(create=FeatureCfg(True, False, ["oc_1"], []), bot_allowed_open_ids=["ou_1"], reset_it_open_ids=["ou_1"], reset_email_domains=["gofo.com"])
    b = StaffOpsBot(cfg, FakeMenuDms().client(), Audit(str(tmp_path / "e.db")), FakeLark())
    from types import SimpleNamespace as NS
    val = {"act": "create_form", "requester": "ou_1", "private": True, "qid": "m"}
    got = []
    b._submit = lambda pool, fn, *a: got.append(a[-1])
    ev = lambda form: NS(event=NS(action=NS(value=val, form_value=form), operator=NS(open_id="ou_1"), context=NS(open_chat_id="oc_1", open_message_id="c")))
    base = {"name": "John Smith", "phone": "7725550001", "country": "US", "org": "TAL-AMG", "post": "sorter"}
    assert "部门" in b.on_card(ev({**base, "dept": "", "dept_text": ""})).toast.content            # neither: refused
    b.on_card(ev({**base, "dept": "12", "dept_text": "JFK"}))
    assert got[-1]["dept"] == "JFK"                                                                # the typed one
    b.on_card(ev({**base, "dept": "12", "dept_text": ""}))
    assert got[-1]["dept"] == "12"


def test_result_menus_are_grouped_by_parent_for_the_card():
    from app.features.menu_grant import _group_paths
    got = dict(_group_paths(["运力规划", "运力规划/运输管理", "运力规划/运输管理/出发到达管理",
                             "运力规划/运输管理/出发到达管理/查看", "运力规划/运输管理/出发到达管理/导出", "服务质量/问题件管理/问题件查询"]))
    assert got["运力规划/运输管理/出发到达管理"] == ["查看", "导出"] and got["服务质量/问题件管理"] == ["问题件查询"]
    assert "运力规划/运输管理" not in got and "运力规划" not in got          # containers are not listed on their own


def test_owner_dm_is_remembered_across_restarts_and_found_by_elimination(tmp_path):
    cfg = Config(fleet=FeatureCfg(True, False, [], []), owner_open_id="ou_own", bot_allowed_open_ids=["ou_own", "ou_it"])
    db = str(tmp_path / "r.db")
    lark = FakeLark()
    lark._groups = {"oc_group": "G"}
    b = StaffOpsBot(cfg, FakeMenuDms().client(), Audit(db), lark)
    # right after a restart, a click in the owner's DM (a chat that is not one of the bot's groups) is allowed
    assert b._access(cfg.fleet, "oc_dm", "ou_own", "fleet") is None
    assert b._access(cfg.fleet, "oc_dm", "ou_it", "fleet")                         # someone else: still denied
    assert b._access(cfg.fleet, "oc_group", "ou_own", "fleet")                     # a group stays whitelist-only, even for the owner
    # ... and a new process knows it without asking Lark again
    lark2 = FakeLark()
    b2 = StaffOpsBot(cfg, FakeMenuDms().client(), Audit(db), lark2)
    assert "oc_dm" in b2._owner_dms and b2._access(cfg.fleet, "oc_dm", "ou_own", "fleet") is None


def test_grant_is_only_for_the_owner_and_grant_allowed_open_ids_not_everyone_in_the_bot_wide_list(tmp_path):
    fake = FakeMenuDms()
    ALL = ["ou_1", "ou_boss", "ou_it"]                       # all three are in BOT_ALLOWED_OPEN_IDS
    def mk(grant_ids):
        cfg = Config(grant=FeatureCfg(True, False, ["oc_1"], grant_ids), bot_allowed_open_ids=ALL, owner_open_id="ou_boss")
        lark = FakeLark()
        return StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / f"g{len(grant_ids)}.db")), lark), lark
    for who, grant_ids, ok in (("ou_it", ["ou_1"], False), ("ou_1", ["ou_1"], True),
                               ("ou_it", [], False), ("ou_boss", [], True)):    # an empty list = the owner only
        b, lark = mk(grant_ids)
        c = Ctx(who, "oc_1", "om_1", private=True)
        b._handle(c, "@_user_1 加权限 DFW01 站点PDA 站点签入")
        b._handle(c, "@_user_1 减权限 7725550001 站点签入")
        assert bool(lark.sent) == ok, (who, grant_ids, lark.replies)
        assert ok or all("需要管理员权限" in r for r in lark.replies[-2:])
        assert ("grant" in b._features_on(who)) == ok and ("grant_rm" in b._features_on(who)) == ok   # the menu button too
        value = {"act": "grant", "requester": who, "gid": 14, "mid": 16790}
        assert bool(b._access(b.cfg.grant, "oc_1", who, "grant") is None) == ok                     # the card click goes through the same check
    assert fake.binds == []


def test_a_grant_admin_may_use_grant_in_any_chat_but_a_non_admin_never_gets_it_in_a_group(tmp_path):
    fake = FakeMenuDms()
    cfg = Config(grant=FeatureCfg(True, False, [], ["ou_1"]), bot_allowed_open_ids=["ou_1", "ou_2"], owner_open_id="ou_boss")
    lark = FakeLark()
    b = StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "r.db")), lark)
    b._handle(Ctx("ou_1", "oc_any", "om_1"), "@_user_1 菜单")
    assert "Menu assign" in str(lark.sent[-1][1])                      # a listed admin sees the button in a group
    b._handle(Ctx("ou_2", "oc_any", "om_2"), "@_user_1 菜单")
    assert "Menu assign" not in str(lark.sent[-1][1])                  # ou_2 is in the bot-wide list but is not a grant admin
    n = len(lark.sent)
    b._handle(Ctx("ou_2", "oc_any", "om_3"), "@_user_1 加权限 DFW01 站点PDA 站点签入")
    assert len(lark.sent) == n and "需要管理员权限" in lark.replies[-1]
    assert fake.binds == []


def test_members_of_a_grant_admin_group_may_grant_in_a_dm_without_being_listed_one_by_one(tmp_path):
    fake = FakeMenuDms()
    cfg = Config(grant=FeatureCfg(True, False, ["oc_1"], []), bot_allowed_open_ids=["ou_boss"], owner_open_id="ou_boss",
                 grant_admin_chat_ids=["oc_it"])
    lark = FakeLark()
    lark._members = {"oc_it": {"ou_it1", "ou_it2"}}
    b = StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "m.db")), lark)
    dm = lambda who: Ctx(who, "oc_dm_" + who, "om_1", private=True)
    assert b._should_handle(type("D", (), {"event": type("E", (), {
        "sender": type("S", (), {"sender_id": type("I", (), {"open_id": "ou_it1"})()})(),
        "message": type("M", (), {"chat_type": "p2p", "chat_id": "oc_dm", "message_id": "m", "mentions": []})()})()})()) is True
    b._handle(dm("ou_it1"), "@_user_1 加权限 DFW01 站点PDA 站点签入")
    assert lark.sent and "多站点临时工" in str(lark.sent[-1][1])                  # an IT-group member gets the confirm card in a DM
    n = len(lark.sent)
    b._handle(Ctx("ou_it1", "oc_1", "om_2"), "@_user_1 加权限 DFW01 站点PDA 站点签入")      # ...and in a group too
    assert len(lark.sent) == n + 1 and "多站点临时工" in str(lark.sent[-1][1])
    n += 1
    b._handle(dm("ou_stranger"), "@_user_1 加权限 DFW01 站点PDA 站点签入")         # a stranger: nothing
    assert len(lark.sent) == n and "管理员" in lark.replies[-1]
    assert "grant" in b._features_on("ou_it2") and "grant" not in b._features_on("ou_stranger")
    assert fake.binds == []


def test_a_listed_admin_can_grant_in_a_dm_without_any_grant_allowed_chat_ids(tmp_path):
    fake = FakeMenuDms()
    cfg = Config(grant=FeatureCfg(True, False, [], ["ou_adm"]), bot_allowed_open_ids=["ou_adm", "ou_boss"], owner_open_id="ou_boss")
    lark = FakeLark()
    b = StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "n.db")), lark)
    b._handle(Ctx("ou_adm", "oc_dm", "om_1", private=True), "@_user_1 加权限 DFW01 站点PDA 站点签入")
    assert lark.sent and "多站点临时工" in str(lark.sent[-1][1])            # the DM chat is not (and cannot be) in a chat whitelist


def test_a_member_of_the_grant_admin_group_sees_the_menu_button_in_any_group_and_others_do_not(tmp_path):
    fake = FakeMenuDms()
    cfg = Config(grant=FeatureCfg(True, False, [], []), bot_allowed_open_ids=["ou_boss", "ou_other"], owner_open_id="ou_boss",
                 grant_admin_chat_ids=["oc_it"])
    lark = FakeLark()
    lark._members = {"oc_it": {"ou_it1"}}
    b = StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "q.db")), lark)
    grp = lambda who, chat: Ctx(who, chat, "om_1")                     # a GROUP message (not private)
    for chat in ("oc_it", "oc_other"):
        b._handle(grp("ou_it1", chat), "@_user_1 菜单")
        assert "Menu assign" in str(lark.sent[-1][1]), chat            # an IT-group member: everywhere
    b._handle(grp("ou_other", "oc_it"), "@_user_1 菜单")
    assert "Menu assign" not in str(lark.sent[-1][1])                  # someone else: never
    b._handle(grp("ou_it1", "oc_other"), "@_user_1 加权限 DFW01 站点PDA 站点签入")
    assert "多站点临时工" in str(lark.sent[-1][1])
    assert fake.binds == []


def test_several_menus_for_the_same_person_in_one_message_one_card_one_click(tmp_path):
    from app.router import route as route_
    fake = FakeMenuDms()
    b, lark = _bot(tmp_path, fake)
    r = route_("加菜单权限，7725550001, 站点签入 到达 集包签入")                      # full-width comma, no stray 权限 word
    assert "权限" not in r.words and r.phones == ("7725550001",)
    b._handle(CTX, "@_user_1 加菜单权限，7725550001, 站点PDA 站点签入 一键卸车")
    (msg_type, card), = lark.sent
    body = card["elements"][0]["text"]["content"]
    assert msg_type == "interactive" and fake.binds == [] and "给谁加权限" in body and "要加的 2 个菜单" in body
    assert "站点签入" in body and "一键卸车" in body
    value = card["elements"][1]["actions"][0]["value"]
    assert value["act"] == "grant_multi" and len(value["menus"]) == 2 and value["phones"] == ["7725550001"]
    assert "处理中" in b.on_card(_click(value)).toast.content
    b._pool.shutdown(wait=True)
    assert len(fake.binds) == 2                                                    # one write per menu, same person
    assert b.on_card(_click(value, who="ou_evil")).toast.content.startswith("只有发起人")
    assert "已处理过" in b.on_card(_click(value)).toast.content


def test_several_menus_one_unknown_grants_nothing_and_names_it(tmp_path):
    fake = FakeMenuDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 加菜单权限 7725550001 站点PDA 站点签入 没有这个菜单")
    assert lark.sent == [] and "没有这个菜单" in lark.replies[-1] and fake.binds == []


def test_several_menus_click_needs_the_grant_whitelist(tmp_path):
    fake = FakeMenuDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 加菜单权限 7725550001 站点PDA 站点签入 一键卸车")
    value = lark.sent[-1][1]["elements"][1]["actions"][0]["value"]
    assert b.on_card(_click(value, who="ou_x", chat="oc_other")).toast.type == "error"
    assert fake.binds == []


def test_a_menu_name_in_the_business_system_and_a_pda_system_is_never_guessed_you_tap_one(tmp_path):
    fake = FakeMenuDms()
    s, _ = svc(tmp_path, fake)
    real = s._hits_anywhere
    def hits(text, exact_only=False):
        h = real(text, exact_only)
        if h and "站点签入" in text:                                               # pretend 业务系统 has it too
            return [((0, "业务系统"), h[0][1], h[0][2], h[0][3])] + list(h)
        return h
    s._hits_anywhere = hits
    out, plan = s.prepare("", "站点签入", CTX, phones=("7725550002",))
    assert out.kind == INVALID and plan is None and len(out.options) == 2 and {o[0] for o in out.options} == {0, 4}


def test_several_menus_look_the_person_up_once_and_a_menu_word_never_touches_external_staff(tmp_path):
    from app.router import route as route_
    fake = FakeMenuDms()
    b, lark = _bot(tmp_path, fake)
    calls = []
    for name in ("search_internal_by_phone", "search_external_by_phone", "search_external_by_name", "search_internal_by_job_number"):
        orig = getattr(b.dms, name)
        setattr(b.dms, name, (lambda n, o: lambda *a, **k: (calls.append(n), o(*a, **k))[1])(name, orig))
    r = route_("加菜单权限 7725550001 站点PDA 站点签入 一键卸车")
    assert r.menu_only and b._reroute(r) is r
    b._handle(CTX, "@_user_1 加菜单权限 7725550001 站点PDA 站点签入 一键卸车")
    assert calls.count("search_internal_by_phone") == 1 and not [c for c in calls if "external" in c]
    assert not route_("加权限 7725550001 LDJ-M88 driver").menu_only                      # a bare 加权限 may still be roles


def test_the_card_shows_the_job_number_the_person_typed_next_to_dms_own_number():
    from app.features.menu_grant import _people
    w = TempWorker(1, "U1", "417688", "W***", "0", ("LAX.H",), phone="4432101736", mold="0", name="Xueming Wang", job_number="GL500726")
    assert "工号 GL500726（编号 417688）" in _people((w,))


def test_current_menu_list_on_the_result_card_is_one_leaf_per_line_with_this_times_menu_first():
    from app.features.menu_grant import _menu_list_lines
    paths = ["服务质量/轨迹管理/轨迹查询", "服务质量/轨迹管理/轨迹查询/查看", "中心操作/异常管理/中心退回管理", "中心操作/异常管理/中心退回管理/修改运单",
             "中心操作/异常管理/中心退回管理/查看"]
    lines = _menu_list_lines(paths, "服务质量/轨迹管理/轨迹查询")
    assert lines[0] == "🆕 **本次新增的**" and lines[1].startswith("▸ 服务质量/轨迹管理/轨迹查询") and "　· 查看" in lines[2]
    assert "**原有的**" in lines and "　· 修改运单" in lines and not any("、" in l for l in lines)
    many = [f"A/B/C/叶子{i}" for i in range(60)]
    big = _menu_list_lines(many, "没有")
    assert big[-1].startswith("…还有 20 项没显示（共 60 项）")


def test_the_result_card_names_whose_permissions_in_the_first_block(tmp_path):
    fake = FakeMenuDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 加菜单权限 7725550001 站点PDA 站点签入")
    value = lark.sent[-1][1]["elements"][1]["actions"][0]["value"]
    b._do_grant("oc_1", "cardR", "ou_1", value)
    card = lark.sent[-1][1]
    first = card["elements"][1]["text"]["content"]                       # element 0 is the @ of the requester
    assert "新增谁的权限" in first and "7725550001" in str(card["elements"][2:4])       # who: right under it, one row per person in columns


def test_a_menu_spelled_like_nothing_offers_the_closest_menus_of_the_whole_tree(tmp_path):
    fake = FakeMenuDms()
    s, _ = svc(tmp_path, fake)
    out, plan = s.prepare("", "签入集包", CTX, phones=("7725550002",))          # no system named, no exact name: look through every tree
    assert out.kind == INVALID and plan is None and "整棵菜单树里没有叫" in out.text
    assert {o[3] for o in out.options} >= {16306, 16816} and fake.binds == []   # to tap, never granted by itself
    out, plan = s.prepare("", "完全不存在的东西", CTX, phones=("7725550002",))
    assert out.kind == INVALID and not getattr(out, "options", ()) and "找不到和" in out.text


def test_a_parent_menu_followed_by_some_of_its_sub_menus_adds_or_removes_just_those(tmp_path):
    fake = FakeMenuDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 加权限 7725550001 站点PDA 入库 集包签入 站点签入")
    card = lark.sent[-1][1]
    value = card["elements"][1]["actions"][0]["value"]
    body = card["elements"][0]["text"]["content"]
    assert value["act"] == "grant_multi" and not value["rm"] and sorted(m for _, m in value["menus"]) == [16790, 16816]
    assert "入库/集包签入" in body and "入库/站点签入" in body and "到达" not in body                   # the other sub-menus are left alone
    b._handle(Ctx("ou_1", "oc_1", "om_9", private=True), "@_user_1 减权限 7725550001 站点PDA 入库 集包签入 站点签入")
    card = lark.sent[-1][1]
    value = card["elements"][1]["actions"][0]["value"]
    assert value["act"] == "grant_multi" and value["rm"] is True and card["header"]["template"] == "red"
    assert "减菜单权限" in card["header"]["title"]["content"] and "要减的 2 个菜单" in card["elements"][0]["text"]["content"]


def test_nothing_changed_is_not_reported_as_removed_zero(tmp_path):
    fake = FakeMenuDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 减权限 7725550001 站点PDA 站点签入")                          # he never had it
    value = lark.sent[-1][1]["elements"][1]["actions"][0]["value"]
    b._do_grant("oc_1", "cardZ", "ou_1", value)
    out = lark.sent[-1][1]
    text = str(out)
    assert "已移除 0 人" not in text and "本来就没有 1 人" in text and out["header"]["title"]["content"] == "已完成 0/1"


def test_a_hand_typed_account_of_any_length_gets_the_menu_permission_card_not_a_digit_count_error(tmp_path):
    """群里有人要给 20250000001 开上下架权限：以前回「是 11 位，应为 10 位」，现在按写的号码检索。"""
    fake = FakeMenuDms()
    fake.people += [{"idstr": "L1", "no": "9001", "phone": "20250000001", "groups": "IFP01", "status": "0", "mold": "1"},
                    {"idstr": "L2", "no": "9002", "phone": "202500000011234", "groups": "IFP01", "status": "0", "mold": "1"}]
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 加权限 20250000001 202500000011234 站点PDA 站点签入")
    (_t, card), = lark.sent
    text = card["elements"][0]["text"]["content"]
    assert "位，应为" not in text and "不是手机号" not in text
    assert "9001" in text and "9002" in text and fake.binds == []              # both found; nothing written before the click
    value = card["elements"][1]["actions"][0]["value"]
    b._do_grant("oc_1", "card1", "ou_1", value)
    assert sorted(x["userIdStr"] for x in fake.binds) == ["L1", "L2"]


def test_a_12_digit_labour_worker_number_works_everywhere_and_opening_a_menu_is_not_a_status_change(tmp_path):
    from app.router import GRANT as G, route as route_
    for t in ("开通 dms 看板权限 202610250001", "给 202610250001 开通 DMS 看板权限", "202610250001 开通看板权限"):
        r = route_("@_user_1 " + t)
        assert r.feature == G and r.phones == ("202610250001",) and r.words == ("看板",), t
    assert route_("@_user_1 开通 7725550001").feature == "status"                      # no 权限 word: still reactivating an account
    assert route_("@_user_1 202610250001").feature == "query" and route_("@_user_1 查 202610250001").phone == "202610250001"
    assert route_("@_user_1 离职 202610250001").phone == "202610250001"
    fake = FakeMenuDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 开通 dms 站点签入权限 202610250001")
    (_t, card), = lark.sent
    body = card["elements"][0]["text"]["content"]
    assert "给谁加权限" in body and "202610250001" in body and "站点签入" in body and lark.replies == [] and fake.binds == []


def test_a_typed_region_the_account_cannot_see_still_resolves_to_its_department(tmp_path):
    from app.core.dms import DmsClient, StaticTokenProvider
    from app.features.create_staff import CreateService
    from app.features.fleet_add import FleetService
    import httpx
    tree = {"code": 200, "data": [{"deptId": 86, "deptName": "NE Team", "children": []}]}
    c = DmsClient("https://x/prod-api", "t", StaticTokenProvider("t"), transport=httpx.MockTransport(lambda r: httpx.Response(200, json=tree)))
    a = Audit(str(tmp_path / "r.db"))
    svc_ = CreateService(c, a, FleetService(c, a, False), dry_run=True, email_domains=[], target_email_domains=[])
    dept, rest, bad = svc_._split_dept(["SHV", "签到", "WE", "Team"])
    assert bad is None and dept == (84, "WE Team") and rest == ["SHV", "签到"]


def test_mentioned_people_become_their_lark_employee_numbers_for_a_grant(tmp_path):
    fake = FakeMenuDms()
    b, lark = _bot(tmp_path, fake)
    eno = {"ou_a": "GL2002", "ou_b": ""}
    lark.employee_no = lambda oid: eno.get(oid)
    lark.user_name = lambda oid: {"ou_b": "王五"}.get(oid, "")
    ctx = Ctx("ou_1", "oc_1", "om_m", mentions=(("@_user_2", "ou_a"), ("@_user_3", "ou_b")))
    b._handle(ctx, "@_user_1 加权限 @_user_2 @_user_3 站点PDA 站点签入")
    assert any("王五" in r and "已跳过" in r for r in lark.replies)                  # the one without a 工号 is named, not guessed
    (_t, card), = [x for x in lark.sent if x[0] == "interactive"]
    assert "2002" in str(card) and "2001" not in str(card) and fake.binds == []         # looked up by employee number; nothing written yet
    value = next(a for e in card["elements"] if e["tag"] == "action" for a in e["actions"])["value"]
    assert value["act"].startswith("grant")
    # nobody resolvable: nothing is sent, the reason is
    lark.sent.clear(); lark.replies.clear()
    b._handle(Ctx("ou_1", "oc_1", "om_n", mentions=(("@_user_3", "ou_b"),)), "@_user_1 加权限 @_user_3 站点PDA 站点签入")
    assert not lark.sent and "没有取到" in lark.replies[-1] or "王五" in lark.replies[-1]
    # too many mentions
    lark.replies.clear()
    many = tuple((f"@_user_{i}", f"ou_{i}") for i in range(2, 40))
    b._handle(Ctx("ou_1", "oc_1", "om_o", mentions=many), "@_user_1 加权限 站点PDA 站点签入")
    assert "最多" in lark.replies[-1]
    # a stranger is refused BEFORE any Lark lookup
    called = []
    lark.employee_no = lambda oid: called.append(oid)
    b._handle(Ctx("ou_x", "oc_1", "om_p", mentions=(("@_user_2", "ou_a"),)), "@_user_1 加权限 @_user_2 站点PDA 站点签入")
    assert called == []


def test_a_grant_takes_people_by_name_number_and_phone_mixed(tmp_path):
    fake = FakeMenuDms()
    b, lark = _bot(tmp_path, fake)
    from app.core.dms import Staff
    people = {"张三": [Staff("INTERNAL", "P2", "2002", "张*", "", "LBB01", "", "0", job_number="GL2002", user_id=1)],
              "john smith": [Staff("INTERNAL", "P1", "2001", "J*", "", "DFW01", "", "0", job_number="GL2001", user_id=1)],
              "重名": [Staff("INTERNAL", "D1", "3001", "", "", "", "", "0"), Staff("INTERNAL", "D2", "3002", "", "", "", "", "0")]}
    names = {"P1": "John Smith", "P2": "张三", "D1": "重名", "D2": "重名"}
    d = b.grant.dms
    d.search_internal_by_name = lambda n: people.get(n.casefold(), [])
    real = d.get_detail
    d.get_detail = lambda uid: ({"userName": "重名"} if uid.startswith("D") else dict(real(uid), userName=names.get(uid, "")))
    b._handle(CTX, "@_user_1 加权限 张三, John Smith 7725550003 站点PDA 站点签入")
    cards = [c for t, c in lark.sent if t == "interactive"]
    assert cards and "2002" in str(cards[-1]) and "2001" in str(cards[-1])             # both names became people
    lark.sent.clear(); lark.replies.clear()
    b._handle(CTX, "@_user_1 加权限 重名 站点PDA 站点签入")
    assert lark.replies and "同名" in lark.replies[-1] and not lark.sent                # two people with that name: nothing granted


def test_the_menu_has_one_grant_form_for_one_or_many_people(tmp_path):
    from app.router import MENU_FORMS, MENU_ITEMS
    assert "单人或多人" in MENU_ITEMS["grant"][0] and "姓名" in MENU_ITEMS["grant"][1] and "@" in MENU_ITEMS["grant"][1]
    title, fields, tpl = MENU_FORMS["grant"]
    assert [f[0] for f in fields] == ["op", "phones", "menu"] and "姓名" in fields[1][1] and "单人" in fields[1][1]
    fake = FakeMenuDms()
    cfg = Config(grant=FeatureCfg(True, False, ["oc_1"], ["ou_1"]), bot_allowed_open_ids=["ou_1"])
    lark = FakeLark()
    b = StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "f.db")), lark)
    b._handle(Ctx("ou_1", "oc_1", "om_1", private=True), "@_user_1 菜单")
    labels = [e["actions"][0]["text"]["content"] for e in lark.sent[-1][1]["elements"] if e["tag"] == "action"]
    assert any("菜单权限" in x and "单人或多人" in x for x in labels)                       # the button is in the menu
    seen = []
    b._pool.submit = lambda fn, ctx, text: seen.append(text)
    b._send_form("oc_1", "om_f", "ou_1", "grant", True)
    submit = lark.sent[-1][1]["elements"][0]["elements"][-1]["value"]
    from types import SimpleNamespace as NS

    def go(phones):
        ev = NS(event=NS(action=NS(value=submit, form_value={"op": "加权限", "phones": phones, "menu": "站点签入"}),
                         operator=NS(open_id="ou_1"), context=NS(open_chat_id="oc_1", open_message_id="c")))
        return b.on_card(ev).toast.content
    assert "已提交" in go("7725550001") and seen[-1] == "加权限 7725550001 站点签入"                          # one number: one person
    assert "已提交" in go("７７２５５５０００１，7725550002；GL2003\n张三、John Smith")
    assert seen[-1] == "加权限 7725550001 7725550002 GL2003 张三 John Smith 站点签入"                       # many, any separator, full-width too


def test_the_result_card_is_titled_done_x_of_y_and_lists_every_person_in_columns(tmp_path):
    fake = FakeMenuDms()
    b, lark = _bot(tmp_path, fake)
    b._handle(CTX, "@_user_1 加权限 DFW01 站点PDA 站点签入")
    b._do_grant("oc_1", "card1", "ou_1", lark.sent[-1][1]["elements"][1]["actions"][0]["value"])
    card = lark.sent[-1][1]
    assert card["header"]["title"]["content"] == "已完成 2/3"                         # 2 changed, 3 people named (one has several sites)
    rows = [e for e in card["elements"] if e["tag"] == "column_set"]
    cells = [[c["elements"][0]["text"]["content"] for c in r["columns"]] for r in rows]
    assert cells[0] == ["**工号 · 姓名**", "**所属组织**", "**结果**"]
    assert any("1001" in r[0] and "✅ 已新增" in r[2] for r in cells) and any("1005" in r[0] and "✅ 已新增" in r[2] for r in cells)
    assert any("1002" in r[0] and "多站点" in r[2] for r in cells)
    assert "全部搞定" not in str(card)                                                  # no extra reassurance block
    fake2 = FakeMenuDms(fail_for={"U1"})
    b2, lark2 = _bot(tmp_path, fake2)
    b2._handle(CTX, "@_user_1 加权限 DFW01 站点PDA 站点签入")
    b2._do_grant("oc_1", "card1", "ou_1", lark2.sent[-1][1]["elements"][1]["actions"][0]["value"])
    assert "❌" in str(lark2.sent[-1][1]) and lark2.sent[-1][1]["header"]["title"]["content"].startswith("已完成 1/")

USERS = {
    "shane.hu": {"open_id": "ou_s", "name": "Yuxuan Hu", "en_name": "Shane Hu", "nickname": "", "employee_no": "GL2002"},
    "irene.yuan": {"open_id": "ou_i", "name": "Haiping Yuan", "en_name": "Irene Yuan", "nickname": "", "employee_no": "GL2001"},
    "fode.gueye": {"open_id": "ou_f", "name": "Fode Gueye", "en_name": "", "nickname": "", "employee_no": ""},
    "yun.liu": {"open_id": "ou_other", "name": "Someone Else", "en_name": "Other Name", "nickname": "", "employee_no": "GL9999"},
    "carl.wu": {"open_id": "ou_c", "name": "Zhenyu Wu", "en_name": "", "nickname": "", "employee_no": "GL2005"},      # no English name on file
}


def fake_find(typed):
    """What Lark.find_users returns: the users behind first.last@ mailboxes (the mailbox match alone is not trusted by the caller)."""
    from app.core.lark import Lark
    out = {}
    for t in typed:
        out[t] = [USERS[x] for x in Lark._email_locals(t) if x in USERS]
    return out


def test_at_names_written_as_plain_text_are_one_person_each_and_looked_up_by_email():
    from app.core.lark_names import resolve_at_names
    text, found, problems = resolve_at_names("加权限 @Shane Hu(Yuxuan Hu)， @Irene Yuan(Haiping Yuan) @Fode Gueye(Fode Gueye) 司机画像", fake_find)
    assert [e for _n, e in found] == ["GL2002", "GL2001"]                                  # "Shane Hu(Yuxuan Hu)" is ONE person
    assert len(problems) == 1 and "Fode Gueye(Fode Gueye)" in problems[0] and "没有读到工号" in problems[0]
    assert "@" not in text and "GL2002" in text and "GL2001" in text and text.rstrip().endswith("司机画像")
    # a mailbox that merely looks alike is not enough: yun.liu@ belongs to somebody called neither "Yuna Liu" nor "Yun Liu"
    text, found, problems = resolve_at_names("加权限 @Yuna Liu(Yun Liu) 司机画像", fake_find)
    assert found == [] and "没找到" in problems[0]
    # the English name is empty / unreadable, but the other name proves it
    text, found, problems = resolve_at_names("加权限 @Carl Wu(Zhenyu Wu) 司机画像", fake_find)
    assert [e for _n, e in found] == ["GL2005"] and not problems
    assert resolve_at_names("加权限 @_user_2 司机画像", fake_find)[0] == "加权限 @_user_2 司机画像"    # a real mention is left to its own path
    assert resolve_at_names("加权限 Yuna 司机画像", fake_find)[0] == "加权限 Yuna 司机画像"             # no @, nothing to do


def test_a_grant_with_plain_text_at_names_resolves_through_lark(tmp_path):
    fake = FakeMenuDms()
    b, lark = _bot(tmp_path, fake)
    lark.find_users = fake_find
    USERS["shane.hu"]["employee_no"] = "GL2002"
    b._handle(CTX, "@_user_1 加权限 @Shane Hu(Yuxuan Hu)， @Fode Gueye(Fode Gueye) 站点PDA 站点签入")
    assert any("Fode" in r and "没有读到工号" in r for r in lark.replies)                 # the one without a number is named
    (_t, card), = [x for x in lark.sent if x[0] == "interactive"]
    assert "2002" in str(card) and fake.binds == []                                     # the other one went on to the confirm card
    lark.sent.clear(); lark.replies.clear()
    b._handle(CTX, "@_user_1 加权限 @Nobody Here 站点PDA 站点签入")
    assert not lark.sent and "没找到" in lark.replies[-1]


def test_a_grant_is_answered_at_once_with_a_working_card_that_is_removed_when_the_real_answer_is_out(tmp_path):
    fake = FakeMenuDms()
    b, lark = _bot(tmp_path, fake)
    sent_ids, recalled = [], []
    lark.send_card_id = lambda chat, card: (sent_ids.append(card), "pm_work")[1]
    lark.recall = lambda mid: recalled.append(mid) or True
    seen_at_the_time = []
    real = b._reroute
    b._reroute = lambda r, ctx: (seen_at_the_time.append(list(sent_ids)), real(r, ctx))[1]
    b.cfg = b.cfg
    b._handle(Ctx("ou_1", "oc_1", "om_w"), "@_user_1 加权限 DFW01 站点PDA 站点签入")
    assert seen_at_the_time and len(seen_at_the_time[0]) == 1                          # the card was out BEFORE the slow part began
    assert "正在处理" in sent_ids[0]["header"]["title"]["content"] and "什么都还没改" in str(sent_ids[0])
    assert recalled == ["pm_work"]                                                      # and it is gone once the confirm card is out
    assert lark.reactions == ["om_w"] and any(t == "interactive" for t, _c in lark.sent)
    # a stranger gets no working card (and nothing else)
    sent_ids.clear(); recalled.clear()
    b._handle(Ctx("ou_x", "oc_1", "om_x"), "@_user_1 加权限 DFW01 站点PDA 站点签入")
    assert sent_ids == [] and recalled == []


def test_run_all_keeps_the_order_stops_new_work_and_raises_errors():
    import threading, time
    from app.core.parallel import SKIPPED, run_all
    seen_threads = set()

    def slow(x):
        seen_threads.add(threading.get_ident())
        time.sleep(0.05 if x % 2 else 0.01)                    # later ones finish first
        return x * 10
    done = []
    assert run_all(range(8), slow, workers=4, on_done=lambda n, res: done.append(n)) == [x * 10 for x in range(8)]
    assert len(seen_threads) > 1 and done == list(range(1, 9))                       # several at once; one callback per finished person
    res = run_all(range(6), lambda x: x, workers=1, stop=lambda r: r == 2)            # a stop rule: nobody after it is started
    assert res[:3] == [0, 1, 2] and all(r is SKIPPED for r in res[3:])

    def boom(x):
        if x == 3:
            raise ValueError("auth")
        return x
    try:
        run_all(range(6), boom, workers=2)
        assert False
    except ValueError:
        pass
    assert run_all([], slow) == []


def test_a_batch_command_gets_the_working_card_too_and_a_stranger_does_not(tmp_path):
    from app.bot import StaffOpsBot
    fake = FakeMenuDms()
    cfg = Config(fleet=FeatureCfg(True, True, ["oc_1"], ["ou_1"]), bot_allowed_open_ids=["ou_1"])
    lark = FakeLark()
    cards, gone = [], []
    lark.send_card_id = lambda chat, card: (cards.append(card), "pm_w")[1]
    lark.recall = lambda mid: gone.append(mid) or True
    b = StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "w.db")), lark)
    b._handle(Ctx("ou_1", "oc_1", "om_b1"), "@_user_1 添加 7725550001 7725550002 DFW01 Driver")
    assert len(cards) == 1 and "正在处理" in cards[0]["header"]["title"]["content"] and "（2 个人）" in str(cards[0]) and gone == ["pm_w"]
    cards.clear(); gone.clear()
    b._handle(Ctx("ou_x", "oc_1", "om_b2"), "@_user_1 添加 7725550001 7725550002 DFW01 Driver")
    assert cards == []
    b._handle(Ctx("ou_1", "oc_1", "om_b3"), "@_user_1 添加 7725550001 DFW01 Driver")           # one person: quick, no card
    assert cards == []


def test_a_card_job_is_listed_in_the_busy_file_while_it_runs_and_the_file_is_empty_afterwards(tmp_path):
    from pathlib import Path
    fake = FakeMenuDms()
    b, lark = _bot(tmp_path, fake)
    busy = tmp_path / "busy"
    b.BUSY_FILE = str(busy)
    seen = []
    b._guarded(lambda chat, msg, who, val: seen.append(busy.read_text(encoding="utf-8")), "oc_1", "m", "ou_1", {"act": "grant"})
    assert seen == ["批量加菜单权限\n"] and busy.read_text(encoding="utf-8") == ""         # named while running, empty when done
    try:
        b._guarded(lambda *a: (_ for _ in ()).throw(RuntimeError("x")), "oc_1", "m", "ou_1", {"act": "swap_batch"})
    except Exception:
        pass
    assert busy.read_text(encoding="utf-8") == ""                                         # a failing job never leaves the marker behind


def test_create_and_reset_commands_get_the_working_card_for_somebody_allowed_only(tmp_path):
    from app.bot import StaffOpsBot
    cfg = Config(create=FeatureCfg(True, True, ["oc_1"], ["ou_1"]), reset=FeatureCfg(True, True, ["oc_1"], ["ou_1"]),
                 bot_allowed_open_ids=["ou_1"], reset_it_open_ids=["ou_1"], reset_email_domains=["gofo.com"])
    lark = FakeLark()
    cards = []
    lark.send_card_id = lambda chat, card: (cards.append(card), "pm_c")[1]
    lark.recall = lambda mid: True
    b = StaffOpsBot(cfg, FakeMenuDms().client(), Audit(str(tmp_path / "c.db")), lark)
    b._handle(Ctx("ou_1", "oc_1", "om_c1"), "@_user_1 重置 7725550001 a@gofo.com")
    assert len(cards) == 1 and "正在处理" in cards[0]["header"]["title"]["content"]
    cards.clear()
    b._handle(Ctx("ou_x", "oc_1", "om_c2"), "@_user_1 创建 TAL-AMG DSP Sorter NE Team 7725550001 a@gmail.com")
    assert cards == []                                                                    # not allowed: no card
