"""The leased attempt executing on this worker thread."""

from contextlib import contextmanager
from contextvars import ContextVar


_attempt = ContextVar("business_task_attempt", default=None)


def current_attempt():
    return _attempt.get()


@contextmanager
def attempt_scope(job):
    token = _attempt.set(job)
    try:
        yield
    finally:
        _attempt.reset(token)
