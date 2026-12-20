"""The progress bar card shared by every batch feature."""
import time

from app.core import progress as P
from app.core.progress import Progress, progress_card


class FakeCardLark:
    def __init__(self):
        self.sent, self.updates = [], []

    def send_card_id(self, chat_id, card):
        self.sent.append((chat_id, card))
        return "pm_1"

    def update_card(self, message_id, card):
        self.updates.append((message_id, card))
        return True


def text(card):
    return card["elements"][0]["text"]["content"]


def test_the_card_shows_a_bar_percent_counts_and_the_last_person():
    c = progress_card("批量离职", 3, 1, 8, False, "EWR Alice")
    t = text(c)
    assert "██████████░░░░░░░░░░" in t and "50%" in t and "已处理 **4 / 8**" in t and "成功 3" in t and "失败 1" in t and "剩余 4" in t and "刚处理：EWR Alice" in t
    assert c["config"]["update_multi"] is True and c["header"]["template"] == "orange" and "进行中" in c["header"]["title"]["content"]
    done = progress_card("批量离职", 8, 0, 8, True, "")
    assert "100%" in text(done) and "░" not in text(done) and done["header"]["template"] == "green" and "已完成" in done["header"]["title"]["content"]
    bad = progress_card("批量离职", 6, 2, 8, True, "")
    assert bad["header"]["template"] == "red" and "有失败" in bad["header"]["title"]["content"]


def test_one_card_is_sent_then_updated_not_sent_again_and_the_last_call_always_lands(monkeypatch):
    lark = FakeCardLark()
    bar = Progress(lark, "oc_1", "批量离职")
    clock = [100.0]
    monkeypatch.setattr(P.time, "monotonic", lambda: clock[0])
    bar(0, 0, 10, "·")                                      # the first call sends the card
    for i in range(1, 6):
        clock[0] += 0.3                                      # faster than the limit: no update
        bar(i, 0, 10, f"p{i}")
    assert len(lark.sent) == 1 and lark.updates == []
    clock[0] += 2.0
    bar(6, 0, 10, "p6")
    assert len(lark.updates) == 1 and "已处理 **6 / 10**" in text(lark.updates[0][1]) and lark.updates[0][0] == "pm_1"
    bar(10, 0, 10, "")                                       # the end is never skipped by the limit
    assert "100%" in text(lark.updates[-1][1]) and len(lark.sent) == 1


def test_small_jobs_and_a_lark_that_cannot_update_cards_show_no_bar():
    lark = FakeCardLark()
    bar = Progress(lark, "oc_1", "x")
    bar(0, 0, 2, "·")
    bar(2, 0, 2, "")
    assert lark.sent == []                                   # fewer than 3 people: no bar
    Progress(object(), "oc_1", "x")(1, 0, 9, "p")           # no send_card_id / update_card (the Sage proxy): silent, no error
