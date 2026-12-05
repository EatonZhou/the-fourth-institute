"""The leased attempt executing on this worker thread."""

from contextlib import contextmanager
from dataclasses import dataclass
from contextvars import ContextVar


_attempt = ContextVar("business_task_attempt", default=None)


def current_attempt() -> dict | None:
    """Return the original claim, isolated from changes to its identity by handlers."""
    claim = _attempt.get()
    return dict(claim) if claim is not None else None


@contextmanager
def attempt_scope(job):
    token = _attempt.set(dict(job))
    try:
        yield
    finally:
        _attempt.reset(token)


@dataclass(frozen=True)
class TaskRetry:
    delay: float
    reason: str
