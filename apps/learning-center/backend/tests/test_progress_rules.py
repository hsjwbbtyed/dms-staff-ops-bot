"""状态判定规则（纯函数）。"""
from lc.services.progress import DOING, DONE, merge_ints, next_status, pdf_progress, video_progress


def test_video_coverage_counts_only_watched_segments():
    assert video_progress(set(range(6)), 60, 10) == 1.0
    assert video_progress({0, 5}, 60, 10) == 2 / 6                 # 拖到结尾不算看完
    assert video_progress({0, 99}, 60, 10) == 1 / 6                # 越界段忽略
    assert video_progress({0}, 61, 10) == 1 / 7                    # 不足 10 秒的尾段也算一段
    assert video_progress({0}, None, 10) == 0.0


def test_pdf_progress():
    assert pdf_progress({1, 2, 3}, 6) == 0.5
    assert pdf_progress({1, 2, 7, 0}, 2) == 1.0


def test_status_transitions():
    assert next_status("todo", "video", 0.0, 0.9) == DOING
    assert next_status(DOING, "video", 0.9, 0.9) == DONE
    assert next_status(DOING, "pdf", 0.99, 0.9) == DOING
    assert next_status(DOING, "pdf", 1.0, 0.9) == DONE
    assert next_status(DOING, "link", 1.0, 0.9) == DOING           # 外链必须学员确认
    assert next_status(DOING, "link", 0, 0.9, mark_done=True) == DONE
    assert next_status(DONE, "video", 0.1, 0.9) == DONE            # 已完成不倒退


def test_merge_ints():
    assert merge_ints("1,3", [2, 3, -1]) == {1, 2, 3}
