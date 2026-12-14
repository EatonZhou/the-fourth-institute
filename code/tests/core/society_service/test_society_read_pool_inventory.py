"""Health inventories managed children, independent of warm-up scheduling.

:module: platform.core
"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from management_portal.society_service.server import LineageReadProcessPool


def test_health_includes_children_that_did_not_run_a_warmup_and_follows_replacement():
    pool = LineageReadProcessPool(0)
    pool.workers = 3
    pool._executor = SimpleNamespace(_processes={
        11: SimpleNamespace(pid=11), 22: SimpleNamespace(pid=22), 33: SimpleNamespace(pid=33)})
    health = pool.health()
    assert health.pop("admission")["active"] == 0
    assert health == {'enabled': True, 'workers': 3, 'worker_pids': [11, 22, 33]}
    pool._executor = SimpleNamespace(_processes={44: SimpleNamespace(pid=44)})
    assert pool.health()['worker_pids'] == [44]
    pool._executor = None
    assert pool.health()['worker_pids'] == []


@pytest.fixture
def single_reader(monkeypatch):
    executor = ThreadPoolExecutor(max_workers=1)
    executor._processes = {}
    monkeypatch.setattr(LineageReadProcessPool, "_new_executor", lambda self: executor)
    pool = LineageReadProcessPool(1)
    try:
        yield pool
    finally:
        pool.close()
        executor.shutdown()


def _wait_queued(pool, count):
    deadline = time.monotonic() + 2
    while pool.health()["admission"]["waiting"] != count:
        assert time.monotonic() < deadline
        time.sleep(.002)


def test_read_burst_waits_past_old_deadline_and_queue_size_in_fifo_order(single_reader):
    pool = single_reader
    running, release = threading.Event(), threading.Event()
    served = []

    def read(i):
        served.append(i)
        if i == 0:
            running.set()
            assert release.wait(10)
        return i

    with ThreadPoolExecutor(max_workers=5) as callers:
        jobs = [callers.submit(pool._submit, read, 0)]
        try:
            assert running.wait(2)
            for i in range(1, 5):
                jobs.append(callers.submit(pool._submit, read, i))
                _wait_queued(pool, i)
            # Keep the only worker busy beyond the former 500 ms cutoff.
            assert not release.wait(.6)
            assert served == [0] and all(not job.done() for job in jobs)
        finally:
            release.set()
        assert [f.result(2) for f in jobs] == served == list(range(5))
    assert pool.health()["admission"] == {"active": 0, "waiting": 0, "queued": 4}


def test_worker_and_submission_errors_release_capacity(single_reader, monkeypatch):
    pool = single_reader
    with monkeypatch.context() as patch:
        def fail(*args):
            raise RuntimeError("executor stopped")
        patch.setattr(pool._executor, 'submit', fail)
        with pytest.raises(RuntimeError, match="executor stopped"):
            pool._submit(int, "1")
    assert not pool.health()["admission"]["active"]
    with pytest.raises(ValueError):
        pool._submit(int, "oops")
    assert pool._submit(int, "2") == 2


def test_close_wakes_waiting_readers_without_inline_fallback(single_reader):
    pool = single_reader
    running, release = threading.Event(), threading.Event()
    with ThreadPoolExecutor(max_workers=2) as callers:
        job = callers.submit(pool._submit, lambda: (running.set(), release.wait(5)))
        try:
            assert running.wait(2)
            waiting = callers.submit(pool._submit, release.set)
            _wait_queued(pool, 1)
            pool.close()
            with pytest.raises(RuntimeError, match="stopping"):
                waiting.result(1)
            assert not release.is_set()
        finally:
            release.set()
        job.result(2)
