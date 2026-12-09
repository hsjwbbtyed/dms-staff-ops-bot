"""Sage 入口：@Sage 发指令 → 本机器人照常处理，消息 / 卡片经 Sage 代理发出；身份按 union_id 换算。"""
import json
import time
import urllib.request
from types import SimpleNamespace as NS

import pytest

from app import sage_bridge as SB
from app.bot import StaffOpsBot
from app.config import Config, FeatureCfg
from app.core.audit import Audit
from app.core.lark import Lark
from tests.helpers import FakeDms, FakeLark

ME, ME_ON = "ou_" + "1" * 32, "on_" + "1" * 32          # the asker: this app's open_id / union_id
OTHER, OTHER_ON = "ou_" + "2" * 32, "on_" + "2" * 32
OWNER = "ou_" + "9" * 32


class FakeIds:
    def __init__(self):
        self.pairs = {ME: ME_ON, OTHER: OTHER_ON}

    def on_of(self, ou):
        return self.pairs.get(ou)

    def ou_of(self, on):
        return {v: k for k, v in self.pairs.items()}.get(on)


class FakeProxy:
    def __init__(self):
        self.calls, self.n = [], 0

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append(json)
        assert headers == {"X-Service-Key": "k"}
        self.n += 1
        out = {"ok": True, "message_id": f"om_s{self.n}", "chat_id": json.get("receive_id") or "oc_1"}
        return NS(json=lambda: out)


def make(tmp_path, fake=None, allowed=(ME,)):
    cfg = Config(status=FeatureCfg(True, False, ["oc_1"], []), reset=FeatureCfg(True, False, ["oc_1"], []),
                 bot_allowed_open_ids=list(allowed), owner_open_id=OWNER, reset_email_domains=["gofo.com"])
    fake = fake or FakeDms()
    main = StaffOpsBot(cfg, fake.client(), Audit(str(tmp_path / "a.db")), FakeLark())
    proxy = FakeProxy()
    sb, entry = SB.build(main, "http://sage/proxy", "k", ids=FakeIds(), http=proxy)
    sb.lark.profile = lambda oid: {"name": "", "employee_no": ""}       # no network in tests
    sb.lark.chat_label = lambda cid: cid
    return main, sb, entry, proxy, fake


def ev(text, mid="om_q1", who=ME_ON):
    return {"chat_id": "oc_1", "chat_type": "group", "message_id": mid, "sender_union": who, "text": text}


def test_a_command_is_claimed_and_answered_through_sage(tmp_path):
    main, sb, entry, proxy, fake = make(tmp_path)
    assert entry.event(ev("@_user_1 离职 7725550001")) == {"claimed": True, "feature": "status"}
    sb._pool.shutdown(wait=True)
    (card,) = [c for c in proxy.calls if c["op"] == "send"]
    assert card["msg_type"] == "interactive" and card["receive_id"] == "oc_1" and card["reply_to"] == "om_q1"
    confirm = card["content"]["elements"][1]["actions"][0]["value"]
    assert confirm["requester"] == ME                                    # button values keep this app's id
    assert main.lark.sent == [] and main.lark.replies == []               # nothing went out as the bot itself


def test_click_on_a_sage_card_runs_with_the_asker_identity(tmp_path):
    main, sb, entry, proxy, fake = make(tmp_path)
    entry.event(ev("@_user_1 离职 7725550001"))
    sb._pool.shutdown(wait=True)
    value = [c for c in proxy.calls if c["op"] == "send"][0]["content"]["elements"][1]["actions"][0]["value"]
    sb._pool = __import__("concurrent.futures").futures.ThreadPoolExecutor(max_workers=2)
    stranger = entry.card({"operator_union": OTHER_ON, "chat_id": "oc_1", "message_id": "om_s1", "value": value})
    assert "只有发起人本人" in stranger["toast"]["content"] and fake.updates == []
    ok = entry.card({"operator_union": ME_ON, "chat_id": "oc_1", "message_id": "om_s1", "value": value})
    assert "处理中" in ok["toast"]["content"]
    sb._pool.shutdown(wait=True)
    assert fake.detail["status"] == "1" and len(fake.updates) == 1
    assert "已由「在职」改为「离职」" in json.dumps(proxy.calls, ensure_ascii=False)
    assert {"op": "react", "message_id": "om_q1", "emoji": "DONE"} in proxy.calls        # 完成 emoji on the question


def test_not_a_command_or_not_allowed_is_left_to_sage(tmp_path):
    main, sb, entry, proxy, fake = make(tmp_path)
    assert entry.event(ev("@_user_1 你好"))["claimed"] is False                    # would be the menu card: Sage answers
    assert entry.event(ev("@_user_1 帮助"))["claimed"] is False
    assert entry.event(ev("@_user_1 司机离职了怎么关账号？"))["claimed"] is False         # a question with our keyword
    assert entry.event(ev("@_user_1 离职"))["claimed"] is True                             # bare command word: our form card
    assert entry.event(ev("@_user_1 离职 7725550001", who="on_unknown"))["claimed"] is False   # no such person
    main, sb, entry, proxy, fake = make(tmp_path, allowed=(OTHER,))
    assert entry.event(ev("@_user_1 离职 7725550001"))["claimed"] is False         # not allowed here: silence on our side
    sb._pool.shutdown(wait=True)
    assert proxy.calls == []


def test_ids_people_see_are_rewritten_values_are_not(tmp_path):
    main, sb, entry, proxy, fake = make(tmp_path)
    sb.lark.reply("om_q", f'<at user_id="{ME}"></at> 好了')
    card = {"elements": [{"tag": "div", "text": {"content": f"<at id={ME}></at>"}},
                         {"tag": "action", "actions": [{"tag": "button", "value": {"requester": ME}}]}]}
    assert sb.lark.send("oc_1", "interactive", card)
    r, s = proxy.calls
    assert r["content"]["text"] == f'<at user_id="{ME_ON}"></at> 好了'
    assert ME_ON in json.dumps(s["content"]["elements"][0]) and s["content"]["elements"][1]["actions"][0]["value"] == {"requester": ME}


def test_dm_to_a_person_goes_by_union_id_owner_notes_stay_on_this_app(tmp_path, monkeypatch):
    main, sb, entry, proxy, fake = make(tmp_path)
    own = []
    monkeypatch.setattr(Lark, "send", lambda self, *a, **k: own.append(a) or True)
    assert sb.lark.send(ME, "text", {"text": "hi"}, id_type="open_id")
    assert proxy.calls[-1]["receive_id"] == ME_ON and proxy.calls[-1]["id_type"] == "union_id"
    assert sb.lark.dm_owner("故障") and own and own[0][0] == OWNER and len(proxy.calls) == 1
    assert sb.lark.send("ou_" + "5" * 32, "text", {"text": "x"}, id_type="open_id") is False     # no union_id: not sent


def test_shared_state_with_the_main_bot(tmp_path):
    main, sb, entry, proxy, fake = make(tmp_path)
    assert sb.alerts is main.alerts and sb.limiter is main.limiter and sb.dms is main.dms
    assert sb.lark.bot_open_id() == SB.SAGE_BOT


def test_http_entry_local_and_keyed(tmp_path):
    main, sb, entry, proxy, fake = make(tmp_path)
    srv = SB.ThreadingHTTPServer(("127.0.0.1", 0), SB._handler(entry, "k"))
    import threading
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"

    def post(path, body, key="k", extra=None):
        req = urllib.request.Request(url + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"X-Sage-Key": key, **(extra or {})})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, {}
    try:
        assert post("/sage/event", ev("@_user_1 你好"), key="wrong")[0] == 401
        assert post("/sage/event", ev("@_user_1 你好"), extra={"X-Forwarded-For": "1.2.3.4"})[0] == 401
        assert post("/sage/event", ev("@_user_1 你好")) == (200, {"claimed": False, "why": "not a command"})
        code, out = post("/sage/card", {"operator_union": ME_ON, "chat_id": "oc_1", "message_id": "m", "value": {"act": "x"}})
        assert code == 200 and out["toast"]["content"] == "未知操作"
    finally:
        srv.shutdown()


def test_off_without_port_or_key(tmp_path, monkeypatch):
    main, *_ = make(tmp_path)
    monkeypatch.delenv("SAGE_BRIDGE_PORT", raising=False)
    assert SB.start_from_env(main) is None
    monkeypatch.setenv("SAGE_BRIDGE_PORT", "0")
    monkeypatch.setenv("SAGE_BRIDGE_KEY_FILE", str(tmp_path / "missing"))
    assert SB.start_from_env(main) is None
