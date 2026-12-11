"""
:module: platform.core
"""
from __future__ import annotations

import json
import time

import pytest

from management_portal.hatg import slow_call_profile
from management_portal.hatg.contracts import InstructionError
from tests.support.hatg_isa_kernel_test_support import CONTEXT, fake, kernel, scheduler_call


def _wait_for_storage(seconds: float) -> None:
    time.sleep(seconds)


def _lines(capsys, count):
    deadline = time.monotonic() + 2
    lines = []
    while len(lines) < count and time.monotonic() < deadline:
        lines.extend(line for line in capsys.readouterr().err.splitlines()
                     if line.startswith("HATG slow instruction profile: "))
        if len(lines) < count:
            time.sleep(.005)
    return lines


def test_slow_handler_logs_where_its_time_went(monkeypatch, capsys):
    """超过阈值的慢指令记录采样调用栈，快指令不记录"""
    monkeypatch.setattr(slow_call_profile, "SAMPLE_AFTER", 0.05)
    monkeypatch.setattr(slow_call_profile, "LOG_AFTER", 0.3)
    with slow_call_profile.track("lineage", "DeliverMessage"):
        _wait_for_storage(0.5)
    with slow_call_profile.track("lineage", "GetResident"):
        _wait_for_storage(0.01)
    lines = _lines(capsys, 1)
    assert len(lines) == 1
    profile = json.loads(lines[0].split(": ", 1)[1])
    assert (profile["owner"], profile["instruction"]) == ("lineage", "DeliverMessage")
    assert profile["samples"] >= 3
    frames = dict(profile["frames"])
    waiting = next(frame for frame in frames if frame.endswith(" _wait_for_storage"))
    assert frames[waiting] == profile["samples"]
    assert profile["innermost"][0][0].startswith('tests/core/hatg/test_slow_call_profile.py:')


def test_concurrent_slow_instructions_share_detail_but_each_logs_elapsed(monkeypatch, capsys):
    """同一操作并发执行时只取一份剖析，其他操作可以独立取样。"""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Event, get_ident

    monkeypatch.setattr(slow_call_profile, "SAMPLE_AFTER", 0)
    monkeypatch.setattr(slow_call_profile, "LOG_AFTER", 0)
    monkeypatch.setattr(slow_call_profile, "INTERVAL", .005)
    original = slow_call_profile._sample_calls
    sampled_threads = set()
    sampled = Event()
    entered = Barrier(5)
    finish = Event()

    def observe(due):
        original(due)
        sampled_threads.update(call["thread_id"] for call in due)
        if len(sampled_threads) >= 2:
            sampled.set()

    def run(instruction):
        with slow_call_profile.track("lineage", instruction, scope="instruction"):
            entered.wait(3)
            assert finish.wait(3)
        return get_ident()

    monkeypatch.setattr(slow_call_profile, "_sample_calls", observe)
    with ThreadPoolExecutor(max_workers=4) as workers:
        reads = [workers.submit(run, "GetLineage") for _ in range(3)]
        deliver = workers.submit(run, "PrepareResidentInput")
        entered.wait(3)
        try:
            assert sampled.wait(2)
        finally:
            finish.set()
        read_threads = {task.result() for task in reads}
        assert deliver.result() in sampled_threads
    assert len(sampled_threads & read_threads) == 1
    rows = [json.loads(line.removeprefix("HATG slow instruction profile: "))
            for line in _lines(capsys, 4)]
    assert len(rows) == 4
    assert all(row["owner"] == "lineage" and row["scope"] == "instruction"
               and row["seconds"] >= 0 for row in rows)
    reads = [row for row in rows if row["instruction"] == "GetLineage"]
    assert len(reads) == 3
    assert sum(bool(row["samples"]) for row in reads) == 1
    assert all(bool(row["samples"]) == bool(row["innermost"]) for row in rows)
    assert all(bool(row["samples"]) == bool(row["frames"]) for row in rows)


def test_cooldown_expires_and_unsampled_failures_still_log(monkeypatch, capsys):
    """采样间隔内失败仍有摘要，间隔到期后可再次记录堆栈。"""
    from threading import Event
    from types import SimpleNamespace

    sampled = Event()
    original = slow_call_profile._sample_calls
    now = [10000.]

    def observe(due):
        original(due)
        sampled.set()

    monkeypatch.setattr(slow_call_profile, "time",
                        SimpleNamespace(monotonic=lambda: now[0], sleep=time.sleep))
    monkeypatch.setattr(slow_call_profile, "INTERVAL", .005)
    monkeypatch.setattr(slow_call_profile, "SAMPLE_AFTER", .5)
    monkeypatch.setattr(slow_call_profile, "LOG_AFTER", 2)
    monkeypatch.setattr(slow_call_profile, "_sample_calls", observe)

    def tracked(wait):
        with slow_call_profile.track("execution", "CheckQuota"):
            now[0] += 3
            if wait:
                assert sampled.wait(2)
                sampled.clear()
            else:
                raise ValueError("handler failed")

    tracked(True)
    with pytest.raises(ValueError, match="handler failed"):
        tracked(False)
    now[0] += 60
    tracked(True)
    rows = [json.loads(line.removeprefix("HATG slow instruction profile: "))
            for line in _lines(capsys, 3)]
    assert len(rows) == 3
    assert [bool(row["frames"]) for row in rows] == [True, False, True]
    assert all(row["seconds"] == 3 for row in rows)


def test_kernel_receipts_and_authorization_during_profile_cooldown(kernel, fake, monkeypatch, capsys):
    """同一指令的提交、重放和权限撤销都记录耗时，处理器只执行一次。"""
    from threading import Event

    sampled = Event()
    original = slow_call_profile._sample_calls

    def observe(due):
        original(due)
        sampled.set()

    monkeypatch.setattr(slow_call_profile, "_sample_calls", observe)
    monkeypatch.setattr(slow_call_profile, "SAMPLE_AFTER", 0)
    monkeypatch.setattr(slow_call_profile, "LOG_AFTER", 0)
    monkeypatch.setattr(slow_call_profile, "INTERVAL", .005)
    denied = False

    def authorize(*args):
        if denied:
            raise InstructionError("instruction.forbidden", "fixture denial")
        assert sampled.wait(2)

    kernel._authorize = authorize
    call = scheduler_call(idempotency_key="sampled-receipt")
    first = kernel.execute(call, CONTEXT)
    replay = kernel.execute(call, CONTEXT)
    denied = True
    refused = kernel.execute(call, CONTEXT)
    assert first.status == replay.status == "committed"
    assert replay.replayed and replay.instruction_id == first.instruction_id
    assert refused.error["code"] == "instruction.forbidden"
    assert len(fake.calls) == 1
    rows = [json.loads(line.removeprefix("HATG slow instruction profile: "))
            for line in _lines(capsys, 3)]
    assert [(row["owner"], row["instruction"], row["scope"]) for row in rows] == [
        ("execution", "UpdateProviderAccount", "instruction")] * 3
    assert [bool(row["samples"]) for row in rows] == [True, False, False]

def test_reader_finishes_while_sampler_and_cold_kernel_builder_are_busy(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from types import SimpleNamespace
    from management_portal.hatg import kernel as kernel_module, routing

    sampling, building, release = Event(), Event(), Event()

    def sample(_calls):
        sampling.set()
        assert release.wait(5)

    def build():
        if not building.is_set():
            building.set()
            assert release.wait(5)
        return SimpleNamespace(owner="lineage")

    def read():
        with slow_call_profile.track("lineage", "GetLineageDiagnostics", scope="instruction"):
            return routing.kernel_for("lineage", required=True)

    monkeypatch.setattr(slow_call_profile, "SAMPLE_AFTER", 0)
    monkeypatch.setattr(slow_call_profile, "_sample_calls", sample)
    monkeypatch.setattr(kernel_module, "_KERNELS", {})
    monkeypatch.setattr(routing, "entry_ports", lambda: SimpleNamespace(kernel_builders={"lineage": build}))
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(read)
        try:
            assert building.wait(2) and sampling.wait(2)
            published = pool.submit(read).result(timeout=1)
        finally:
            release.set()
        assert first.result() is published
