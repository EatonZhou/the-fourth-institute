"""Share one in-progress call between matching requests in a single process."""

from concurrent.futures import Future
from copy import deepcopy
from threading import Lock
from typing import Callable, Hashable, TypeVar


T = TypeVar("T")


class InFlightRequests:
    """Callers supply the actor and all operation-specific inputs in the key.

    No lock is held during the operation or wait. Results are not cached.
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._pending: dict[Hashable, Future] = {}

    def run(self, key: Hashable, operation: Callable[[], T]) -> T:
        future = Future()
        with self._lock:
            current = self._pending.setdefault(key, future)
        if current is not future:
            return deepcopy(current.result())
        try:
            result = operation()
        except BaseException as exc:
            future.set_exception(exc)
            raise
        else:
            future.set_result(result)
            return result
        finally:
            with self._lock:
                del self._pending[key]
