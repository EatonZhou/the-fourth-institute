"""Wait for database capacity without rejecting reads on a latency target."""
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
import threading

from management_common.operation.errors import OperationError

read_checkout = ContextVar("database_read_admission", default=False)
_counts = Counter()
_counts_lock = threading.Lock()


@contextmanager
def checkout_policy(*, read_only):
    token = read_checkout.set(read_only)
    try:
        yield
    finally:
        read_checkout.reset(token)


def read_diagnostics():
    with _counts_lock:
        return dict(_counts)


def read_capacity_error(stage="unknown"):
    with _counts_lock:
        _counts[stage + "_rejected"] += 1
    return OperationError("数据库读取暂时繁忙，请稍后重试", code="database.busy", http_status=503,
                          retryable=True, commit_state="not_committed", details={"read_stage": stage})


def wait_for_read(wait, stage, timeout=None):
    """Only an explicit deadline can expire. Never replay the operation."""
    if not (wait() if timeout is None else wait(timeout=max(0, timeout))):
        raise read_capacity_error(stage)
    with _counts_lock:
        _counts[stage + "_resumed"] += 1


def _wait_for_slot(gate, pool):
    # Semaphore.release() only happens when a borrower returns. A pool may
    # instead close with outstanding loans. Poll for shutdown, never for age.
    while not pool.closed:
        if gate.acquire(timeout=1):
            return True
    if read_checkout.get():
        raise read_capacity_error("pool_closed")
    from psycopg_pool import PoolClosed
    raise PoolClosed("Connection pool closed while waiting for a slot")


@contextmanager
def permit(gate, *, stage, timeout=None, pool=None):
    if not gate.acquire(blocking=False):
        if pool is not None and timeout is None:
            def acquire():
                return _wait_for_slot(gate, pool)
        else:
            acquire = gate.acquire
        if read_checkout.get():
            wait_for_read(acquire, stage, timeout)
        elif timeout is None:
            acquire()
        elif not acquire(timeout=timeout):
            from psycopg_pool import PoolTimeout
            raise PoolTimeout("Timed out waiting for a database checkout")
    try:
        yield
    finally:
        gate.release()
