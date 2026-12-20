"""Keepalive: a network blip must not silence the pings for an hour, and must not be reported as an expired login."""
import dataclasses

import httpx

from app.core.dms import DmsAuthError
from tests.helpers import FakeDms
from tests.test_bot import bot


def rig(tmp_path, effects, interval=600):
    b, lark = bot(tmp_path, FakeDms())
    b.cfg = dataclasses.replace(b.cfg, dms_keepalive_s=interval)
    seq = iter(effects)
    sent = []
    b.alerts._send = sent.append

    def ping():
        e = next(seq)
        if e:
            raise e
    b.dms.keepalive = ping
    return b, sent


def test_ok_pings_wait_the_normal_interval(tmp_path):
    b, sent = rig(tmp_path, [None])
    assert b.keepalive_step(0) == (0, 600) and sent == []


def test_a_dns_blip_retries_in_a_minute_and_stays_quiet_until_it_lasts(tmp_path):
    blip = httpx.ConnectError("[Errno -3] Temporary failure in name resolution")
    b, sent = rig(tmp_path, [blip, blip, blip, blip, None])
    fails, wait = b.keepalive_step(0)
    assert (fails, wait) == (1, 60) and sent == []             # not an hour of silence, no alert yet
    fails, wait = b.keepalive_step(fails)
    assert (fails, wait) == (2, 60) and sent == []
    fails, wait = b.keepalive_step(fails)
    assert (fails, wait) == (3, 60) and len(sent) == 1         # third in a row: tell the owner, and say it is the network
    assert "网络" in sent[0] and "不是登录失效" in sent[0]
    fails, wait = b.keepalive_step(fails)
    assert (fails, wait) == (4, 60) and len(sent) == 1         # no repeat
    assert b.keepalive_step(fails) == (0, 600)                 # recovered: back to the normal interval


def test_a_short_keepalive_interval_is_never_stretched_by_the_retry(tmp_path):
    b, _ = rig(tmp_path, [httpx.ConnectError("x")], interval=30)
    assert b.keepalive_step(0)[1] == 30


def test_a_real_login_failure_alerts_at_once_and_backs_off_an_hour(tmp_path):
    b, sent = rig(tmp_path, [DmsAuthError(401, "expired")])
    assert b.keepalive_step(0) == (0, 3600)
    assert len(sent) == 1 and "登录已失效" in sent[0]
