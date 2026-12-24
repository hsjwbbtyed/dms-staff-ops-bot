"""Run the same job for many people, a few at a time, and hand the answers back in the order the people were given.

Batches used to go one person after another, so the wait grew with every name. Everything here is plain worker threads: no sleeping,
no polling; the caller gets a progress callback each time somebody finishes (event-driven), and a "stop" rule (DMS auth failure,
DMS down) that keeps the people not yet started from being touched at all."""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Iterable

SKIPPED: Any = object()          # the result for somebody who was never started because a stop rule fired first

READ_WORKERS = 4                 # lookups only
WRITE_WORKERS = 3                # DMS writes: a little gentler (each person is also serialised by @per_user)


def run_all(items: Iterable, fn: Callable[[Any], Any], workers: int = READ_WORKERS, stop: Callable[[Any], bool] | None = None,
            on_done: Callable[[int, list], None] | None = None) -> list:
    """[fn(item) for item in items], at most `workers` at a time, in input order. SKIPPED stands in for the people not started after
    `stop(result)` was true. `on_done(finished_count, results_so_far)` runs in the calling thread whenever one finishes.
    An exception in fn (an auth failure, say) is raised here, after the others in flight have finished."""
    items = list(items)
    results: list = [SKIPPED] * len(items)
    if not items:
        return results
    halted = threading.Event()

    def one(i: int):
        if halted.is_set():
            return i, SKIPPED
        res = fn(items[i])
        if stop and stop(res):
            halted.set()
        return i, res
    n = 0
    first_error: BaseException | None = None
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(items)))) as ex:
        futures = [ex.submit(one, i) for i in range(len(items))]
        for fut in as_completed(futures):
            try:
                i, res = fut.result()
                results[i] = res
            except BaseException as e:  # noqa: BLE001 - kept, raised once everything in flight is over
                first_error = first_error or e
                halted.set()
            n += 1
            if on_done:
                on_done(n, results)
    if first_error:
        raise first_error
    return results
