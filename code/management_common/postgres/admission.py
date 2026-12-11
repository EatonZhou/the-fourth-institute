"""Admission to bounded database checkouts during an ordinary ISA read."""
from contextlib import contextmanager
from contextvars import ContextVar

from management_common.operation.errors import OperationError

read_checkout = ContextVar("database_read_admission", default=False)


@contextmanager
def checkout_policy(*, read_only):
    token = read_checkout.set(read_only)
    try:
        yield
    finally:
        read_checkout.reset(token)


def read_capacity_error():
    return OperationError("数据库读取容量暂时不可用", code="database.busy", http_status=503,
                          retryable=True, commit_state="not_committed")


@contextmanager
def permit(gate, *, timeout=None):
    if read_checkout.get():
        if not gate.acquire(blocking=False):
            raise read_capacity_error()
    elif timeout is None:
        gate.acquire()
    elif not gate.acquire(timeout=timeout):
        from psycopg_pool import PoolTimeout
        raise PoolTimeout("Timed out waiting for a database checkout")
    try:
        yield
    finally:
        gate.release()
