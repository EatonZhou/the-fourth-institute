"""One short contention budget for all checkouts in an ordinary ISA read."""
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
import threading
import time

from management_common.operation.errors import OperationError

READ_WAIT_SECONDS = 0.075
read_checkout = ContextVar("database_read_admission", default=False)
_remaining = ContextVar("database_read_wait_remaining", default=READ_WAIT_SECONDS)
_counts = Counter()
_counts_lock = threading.Lock()


@contextmanager
def checkout_policy(*, read_only):
    budget = _remaining.set(READ_WAIT_SECONDS) if read_only and not read_checkout.get() else None
    token = read_checkout.set(read_only)
    try:
        yield
    finally:
        read_checkout.reset(token)
        if budget is not None:
            _remaining.reset(budget)


def read_diagnostics():
    with _counts_lock:
        return dict(_counts)


def read_capacity_error(stage="unknown"):
    with _counts_lock:
        _counts[stage + "_rejected"] += 1
    return OperationError("数据库读取暂时繁忙，请稍后重试", code="database.busy", http_status=503,
                          retryable=True, commit_state="not_committed", details={"read_stage": stage})


def wait_for_read(wait, stage, timeout=None):
    """Called only after a failed immediate acquire. Never replay a query."""
    remaining = _remaining.get()
    allowed = remaining if timeout is None else min(remaining, timeout)
    if allowed <= 0:
        raise read_capacity_error(stage)
    start = time.monotonic()
    try:
        acquired = wait(timeout=allowed)
    finally:
        _remaining.set(max(0.0, remaining - (time.monotonic() - start)))
    if not acquired:
        raise read_capacity_error(stage)
    with _counts_lock:
        _counts[stage + "_resumed"] += 1


@contextmanager
def permit(gate, *, stage, timeout=None):
    if read_checkout.get():
        if not gate.acquire(blocking=False):
            wait_for_read(gate.acquire, stage, timeout)
    elif timeout is None:
        gate.acquire()
    elif not gate.acquire(timeout=timeout):
        from psycopg_pool import PoolTimeout
        raise PoolTimeout("Timed out waiting for a database checkout")
    try:
        yield
    finally:
        gate.release()
