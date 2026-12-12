"""Health inventories managed children, independent of warm-up scheduling.

:module: platform.core
"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from management_portal.society_service import server
from management_portal.society_service.errors import SocietyServiceUnavailable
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


def test_read_burst_fifo_and_bounded_overflow(single_reader, monkeypatch):
    pool = single_reader
    monkeypatch.setattr(server, "READ_QUEUE_SECONDS", 3.0)
    running, release = threading.Event(), threading.Event()
    served = []

    def read(i):
        served.append(i)
        if i == 0:
            running.set()
            assert release.wait(5)
        return i

    with ThreadPoolExecutor(max_workers=3) as callers:
        first = callers.submit(pool._submit, read, 0)
        try:
            assert running.wait(2)
            second = callers.submit(pool._submit, read, 1)
            _wait_queued(pool, 1)
            third = callers.submit(pool._submit, read, 2)
            _wait_queued(pool, 2)
            with pytest.raises(SocietyServiceUnavailable, match="busy") as busy:
                pool._submit(read, 3)
            assert busy.value.retryable and busy.value.commit_state == "not_committed"
            assert served == [0]
        finally:
            release.set()
        assert [f.result(2) for f in (first, second, third)] == served == [0, 1, 2]
    stats = pool.health()["admission"]
    assert stats["waiting"] == stats["active"] == 0
    assert stats["queued"] == 2 and stats["overflow"] == 1


def test_timeout_never_runs_later_and_errors_release_capacity(single_reader, monkeypatch):
    pool = single_reader
    monkeypatch.setattr(server, "READ_QUEUE_SECONDS", .02)
    running, release = threading.Event(), threading.Event()
    with ThreadPoolExecutor(max_workers=1) as caller:
        job = caller.submit(pool._submit, lambda: (running.set(), release.wait(4)))
        try:
            assert running.wait(2)
            with pytest.raises(SocietyServiceUnavailable, match="busy"):
                pool._submit(release.set)
            assert not release.is_set() and pool.health()["admission"]["timeouts"] == 1
        finally:
            release.set()
        job.result(2)
    with pytest.raises(ValueError):
        pool._submit(int, "oops")
    assert pool._submit(int, "2") == 2


def test_close_wakes_waiting_readers_without_inline_fallback(single_reader, monkeypatch):
    pool = single_reader
    monkeypatch.setattr(server, "READ_QUEUE_SECONDS", 10.0)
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
