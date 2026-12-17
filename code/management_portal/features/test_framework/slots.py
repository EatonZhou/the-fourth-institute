"""Instance-wide Test concurrency. Session leases end with the executor."""
from __future__ import annotations
from management_common.runtime_configuration import configuration

from contextlib import ExitStack, contextmanager
import time
from typing import Callable

from .storage import lock_key, store

CAPACITY = {
    # One pytest shard runs one pytest process with its own PostgreSQL.
    "pytest": 32,
    # One browser slot is one Playwright worker.
    "browser": 32,
    # Live tests act on the selected instance as test-actor, one process at a time.
    "live": 1,
}
DEFAULT_MAX_CONCURRENCY = 32
MAX_CONCURRENCY_CEILING = 32


def max_concurrency() -> int:
    """The instance's budget for framework-managed work across all test kinds."""
    raw = configuration().option('PORTAL_TEST_MAX_CONCURRENCY')
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("PORTAL_TEST_MAX_CONCURRENCY must be an integer from 1 to 32") from exc
    if not 1 <= value <= MAX_CONCURRENCY_CEILING:
        raise ValueError("PORTAL_TEST_MAX_CONCURRENCY must be an integer from 1 to 32")
    return value


def _try_slot(kind, name):
    return store().database.try_task_lock(lock_key("slot", kind, str(name)))


@contextmanager
def exclusive(key: str, *, stop: Callable[[], bool], poll_seconds: float = 1.0):
    """Serialize a shared test identity without consuming a global test slot."""
    while True:
        with _try_slot("exclusive", key) as acquired:
            if acquired:
                yield True
                return
        if stop():
            yield False
            return
        time.sleep(poll_seconds)


class SlotLease:
    def __init__(self, kind: str, count: int, stack: ExitStack):
        self.kind = kind
        self.count = count
        self._stack = stack

    def release(self) -> None:
        self.count = 0
        self._stack.close()


def acquire(kind: str, want: int, *, stop: Callable[[], bool], poll_seconds: float = 1.0) -> SlotLease | None:
    """Reserve paired global and kind slots. Release the entire set on partial failure."""
    capacity = CAPACITY[kind]
    global_capacity = max_concurrency()
    want = max(1, min(int(want), capacity, global_capacity))
    while True:
        count = 0
        with ExitStack() as pending:
            for index in range(global_capacity):
                if count == want:
                    break
                with ExitStack() as pair:
                    if not pair.enter_context(_try_slot("global", index)):
                        continue
                    for candidate in range(capacity):
                        if pair.enter_context(_try_slot(kind, candidate)):
                            pending.enter_context(pair.pop_all())
                            count += 1
                            break
                    else:
                        break
            if count:
                return SlotLease(kind, count, pending.pop_all())
        if stop():
            return None
        time.sleep(poll_seconds)
