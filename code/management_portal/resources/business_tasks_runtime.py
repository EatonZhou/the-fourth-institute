"""One leased scanner per database, with retryable and fenced task attempts."""
from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable
from uuid import uuid4

from . import business_tasks_store as store

_LOG = logging.getLogger(__name__)
_HANDLERS: dict[str, tuple[Callable, Callable]] = {}
_REGISTRY_LOCK = threading.Lock()
LEASE_SECONDS = 30
POLL_SECONDS = 2
RUN_SLOTS = 8
EXPIRY_SLOTS = 2
DEADLINE_REASON = "Business task deadline exceeded"


def register(kind, run, on_expired):
    """Declare an idempotent run(task_id, payload) and on_expired(task_id, payload, reason)."""
    if not isinstance(kind, str) or not kind.strip() or not callable(run) or not callable(on_expired):
        raise ValueError("Business task registration requires a kind and both callbacks")
    handlers = (run, on_expired)
    with _REGISTRY_LOCK:
        if _HANDLERS.setdefault(kind, handlers) != handlers:
            raise ValueError(f"Business task kind already registered: {kind}")


class Scanner:
    def __init__(self, handlers):
        self.handlers = handlers
        self.database = store.database()
        self.owner = uuid4().hex
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self._loop, name="business-task-scanner", daemon=True)
        # Only the scanner thread mutates this list. Worker threads own their
        # business I/O and acknowledge their own attempt on a separate connection.
        self.workers = []
        self.renew_at = 0.0

    def start(self):
        self.thread.start()

    def stop(self):
        self.stopping.set()
        self.thread.join(timeout=POLL_SECONDS + 1)

    def _loop(self):
        try:
            while not self.stopping.is_set():
                try:
                    self._scan()
                except Exception as exc:
                    _LOG.error("Business task scan failed (%s)", type(exc).__name__)
                self.stopping.wait(POLL_SECONDS)
        finally:
            with self.database.transaction() as connection:
                store.release_scanner(connection, self.owner)

    def _scan(self):
        self.workers = [(job, worker) for job, worker in self.workers if worker.is_alive()]
        expiry_count = sum(job["state"] == "expiring" for job, _ in self.workers)
        run_count = len(self.workers) - expiry_count
        with self.database.transaction() as connection:
            if self.workers and time.monotonic() >= self.renew_at:
                store.renew(connection, [job for job, _ in self.workers], LEASE_SECONDS)
                self.renew_at = time.monotonic() + LEASE_SECONDS / 3
            if not store.elect(connection, self.owner, LEASE_SECONDS):
                return
            # Expiry has independent capacity so a stalled run cannot prevent
            # its own deadline callback from persisting a business terminal.
            jobs = store.claim(connection, self.owner, self.handlers, expired=True,
                               limit=EXPIRY_SLOTS - expiry_count, lease_seconds=LEASE_SECONDS)
            jobs.extend(store.claim(connection, self.owner, self.handlers, expired=False,
                                    limit=RUN_SLOTS - run_count, lease_seconds=LEASE_SECONDS))
        for job in jobs:
            if self.stopping.is_set():
                break
            worker = threading.Thread(target=self._work, args=(job,), daemon=True,
                                      name=f"business-task-{job['kind']}")
            worker.start()
            self.workers.append((job, worker))

    def _work(self, job):
        run, on_expired = self.handlers[job["kind"]]
        delay = None
        error = ""
        try:
            if job["state"] == "expiring":
                on_expired(job["task_id"], job["payload"], DEADLINE_REASON)
                error = DEADLINE_REASON
            else:
                delay = run(job["task_id"], job["payload"])
                if delay is not None and (
                    isinstance(delay, bool) or not isinstance(delay, (int, float))
                    or not math.isfinite(delay) or delay <= 0
                ):
                    raise ValueError("Business task handler must return None or a positive delay in seconds")
        except Exception as exc:
            # Arbitrary exception messages may contain credentials or request bodies.
            error = type(exc).__name__
            delay = min(300, 2 ** min(job["attempts"], 9))
            _LOG.warning("Business task %s/%s attempt %d failed (%s)",
                         job["kind"], job["task_id"], job["attempts"], error)
        try:
            with self.database.transaction() as connection:
                store.finish(connection, job, delay=delay, error=error)
        except Exception as exc:
            _LOG.error("Could not acknowledge business task %s/%s (%s)",
                       job["kind"], job["task_id"], type(exc).__name__)


def web_lifespan(contributors):
    """Populate the dispatch table in every fresh Web process, then compete for its scan lease."""
    for _, register_handlers in contributors:
        register_handlers()
    with _REGISTRY_LOCK:
        handlers = _HANDLERS.copy()
    if not handlers:
        return None
    scanner = Scanner(handlers)
    scanner.start()
    return scanner.stop
