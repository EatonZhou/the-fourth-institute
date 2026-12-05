"""One leased scanner per database, with retryable and fenced task attempts."""
from __future__ import annotations

import hashlib
import logging
import math
import threading
import time
from contextvars import ContextVar
from collections.abc import Callable
from uuid import uuid4

from management_common.tasks import store
from management_common.tasks.kinds import declaration
from management_common.tasks.attempts import attempt_scope
from management_common.portal.database import _database_schema, portal_database_url
from management_common.postgres_notifications import listen, notifications

_LOG = logging.getLogger(__name__)
_HANDLERS: dict[str, tuple[Callable, ...]] = {}
_LOADING = ContextVar("business_task_registration", default=None)
_REGISTRY_LOCK = threading.Lock()
LEASE_SECONDS = 30
POLL_SECONDS = 2
RUN_SLOTS = 8
EXPIRY_SLOTS = 2
DEADLINE_REASON = "Business task deadline exceeded"


def register(kind, run, on_expired, *, on_cancel=None):
    """Register run, expiry and optional idempotent cancellation reconciliation.

    Cancellation returns None after confirmation or a positive retry delay.
    """
    if not isinstance(kind, str) or not kind.strip() or not callable(run) or not callable(on_expired):
        raise ValueError("Business task registration requires a kind and both callbacks")
    if on_cancel is not None and not callable(on_cancel):
        raise ValueError('Cancellation handler must be callable')
    handlers = (run, on_expired) if on_cancel is None else (run, on_expired, on_cancel)
    with _REGISTRY_LOCK:
        registry = _LOADING.get()
        if registry is None:
            registry = _HANDLERS
        if registry.setdefault(kind, handlers) != handlers:
            raise ValueError(f"Business task kind already registered: {kind}")


class Scanner:
    def __init__(self, handlers, owner_service="Web", leadership_changed=None):
        self.owner_service = owner_service
        self.leadership_changed = leadership_changed
        self.woken = threading.Event()
        self.worker_lock = threading.Lock()
        self.listener = threading.Thread(target=self._listen, name="business-task-wakeup", daemon=True)
        self.handlers = handlers
        self.cancel_handlers = {kind: callbacks[2] for kind, callbacks in handlers.items() if len(callbacks) == 3}
        self.database = store.database()
        self.owner = uuid4().hex
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self._loop, name="business-task-scanner", daemon=True)
        # worker_lock serializes scanner and immediate claims on this list. Worker threads own their
        # business I/O and acknowledge their own attempt on a separate connection.
        self.workers = []
        self.completed = set()
        self.lease_expires_at = 0.0
        self.renew_at = 0.0
        self.leader = False
        self.subscribed = threading.Event()
        self.due_at = 0.0

    def start(self):
        self.thread.start()
        self.listener.start()

    def stop(self):
        self.stopping.set()
        self.woken.set()
        self.listener.join(timeout=POLL_SECONDS + 1)
        self.thread.join(timeout=POLL_SECONDS + 1)

    def _listen(self):
        channel = "business_tasks_wake"
        wanted = f"{_database_schema('business_tasks')}:{self.owner_service}"
        while not self.stopping.is_set():
            try:
                with listen(portal_database_url(), channel, connect_timeout=3) as connection:
                    self.subscribed.set()
                    self.woken.set()
                    while not self.stopping.is_set():
                        with notifications(connection, timeout=1, stop_after=1) as events:
                            for event in events:
                                if event.payload == wanted:
                                    self.woken.set()
            except Exception as exc:
                self.subscribed.clear()
                self.woken.set()
                _LOG.warning("Task wakeup unavailable (%s)", type(exc).__name__)
                self.stopping.wait(POLL_SECONDS)

    def _loop(self):
        try:
            while not self.stopping.is_set():
                requested = self.woken.is_set()
                if requested:
                    self.woken.clear()
                now = time.monotonic()
                try:
                    with self.worker_lock:
                        became_leader = self._renew(now)
                        if self.leader and (requested or became_leader or now >= self.due_at):
                            self._scan()
                except Exception as exc:
                    _LOG.error("Business task scan failed (%s)", type(exc).__name__)
                    self.stopping.wait(POLL_SECONDS)
                now = time.monotonic()
                timeout = max(0, self.renew_at - now)
                if self.leader:
                    timeout = min(timeout, max(0, self.due_at - now))
                self.woken.wait(timeout)
        finally:
            self.leader = False
            if self.leadership_changed:
                self.leadership_changed()
            with self.database.transaction() as connection:
                store.release_scanner(connection, self.owner, owner_service=self.owner_service)

    def _renew(self, now):
        if now < self.renew_at:
            return False
        was_leader = self.leader
        continuously_owned = was_leader and now < self.lease_expires_at
        with self.database.transaction() as connection:
            active = [job for job, worker in self.workers if worker.is_alive()]
            if active:
                store.renew(connection, active, LEASE_SECONDS)
            elected = store.elect(connection, self.owner, LEASE_SECONDS, owner_service=self.owner_service)
        self.lease_expires_at = now + LEASE_SECONDS if elected else 0.0
        self.leader = elected
        self.renew_at = now + LEASE_SECONDS / 3
        gained = elected and not continuously_owned
        if self.leadership_changed and (elected != was_leader or gained):
            self.leadership_changed()
        return gained

    def _scan(self):
        self._renew(time.monotonic())
        if not self.leader:
            return
        self.workers = [(job, worker) for job, worker in self.workers if worker.is_alive() and worker not in self.completed]
        self.completed.clear()
        expiry_count = sum(job["state"] == "expiring" for job, _ in self.workers)
        run_count = len(self.workers) - expiry_count
        with self.database.transaction() as connection:
            # Default cancellation needs no callback. A live attempt resolves its
            # own request through fenced finish(); abandoned attempts are reclaimable.
            store.settle_cancellations(connection, self.owner_service, self.cancel_handlers, RUN_SLOTS)
            # Expiry has independent capacity so a stalled run cannot prevent
            # its own deadline callback from persisting a business terminal.
            jobs = store.claim(connection, self.owner, self.handlers, expired=True,
                               limit=max(0, EXPIRY_SLOTS - expiry_count), lease_seconds=LEASE_SECONDS, owner_service=self.owner_service)
            jobs.extend(store.claim(connection, self.owner, self.handlers, expired=False,
                                    limit=RUN_SLOTS - run_count, lease_seconds=LEASE_SECONDS, owner_service=self.owner_service))
            delay = store.next_wakeup(connection, self.owner_service)
            if not self.subscribed.is_set():
                delay = min(POLL_SECONDS, delay)
            self.due_at = time.monotonic() + delay
        for job in jobs:
            if self.stopping.is_set():
                break
            self._launch(job)

    def _launch(self, job):
        worker = threading.Thread(target=self._work, args=(job,), daemon=True,
                                  name=f"business-task-{job['kind']}")
        worker.start()
        self.workers.append((job, worker))

    def advance(self, kind, task_id):
        with self.worker_lock:
            if self.stopping.is_set() or kind not in self.handlers:
                return False
            if sum(w.is_alive() and j["state"] != "expiring" for j, w in self.workers) >= RUN_SLOTS:
                self.woken.set()
                return False
            with self.database.transaction() as connection:
                job = store.claim_one(connection, self.owner, kind, task_id,
                                      owner_service=self.owner_service, lease_seconds=LEASE_SECONDS)
            if job is None:
                return False
            self._launch(job)
            return True

    def _work(self, job):
        try:
            self._run_job(job)
        finally:
            with self.worker_lock:
                self.completed.add(threading.current_thread())
                self.woken.set()

    def _run_job(self, job):
        cancel = self.cancel_handlers.get(job["kind"])
        if cancel is None:
            self._execute(job)
            return
        # A lease can expire while an external action is still returning. Serialize
        # run, expiry and cancellation across all live attempts of this generation.
        identity = "\0".join((_database_schema("business_tasks"), job["kind"], job["task_id"]))
        key = int.from_bytes(hashlib.sha256(identity.encode()).digest()[:8], "big", signed=True)
        with self.database.advisory_lock(key, blocking=False) as held:
            if not held:
                with self.database.transaction() as connection:
                    store.finish(connection, job, delay=1, error="Action still running", defer_cancel=True)
                return
            with self.database.read() as connection:
                current = store.owned_attempt(connection, job)
            if current is not None:
                self._execute(dict(current), cancel)

    def _execute(self, job, cancel=None):
        handlers = self.handlers.get(job["kind"])
        delay = None
        error = ""
        terminal_state = None
        try:
            if job.get("cancel_requested_at"):
                if cancel is not None:
                    with attempt_scope(job):
                        delay = cancel(job["task_id"], job["payload"])
            elif handlers is None:
                error = "没有处理方"
            elif job["state"] == "expiring":
                with attempt_scope(job):
                    handlers[1](job["task_id"], job["payload"], DEADLINE_REASON)
                error = DEADLINE_REASON
            else:
                with attempt_scope(job):
                    delay = handlers[0](job["task_id"], job["payload"])
            from management_common.tasks.attempts import TaskFailure, TaskRetry
            if isinstance(delay, TaskFailure):
                terminal_state, error, delay = "failed", delay.reason, None
            elif isinstance(delay, TaskRetry):
                delay, error = delay.delay, delay.reason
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
                store.finish(connection, job, state=terminal_state, delay=delay, error=error,
                             defer_cancel=cancel is not None and (not job["cancel_requested_at"] or delay is not None))
        except Exception as exc:
            _LOG.error("Could not acknowledge business task %s/%s (%s)",
                       job["kind"], job["task_id"], type(exc).__name__)


_SCANNERS = {}


def holds_scanner_lease(owner_service):
    with _REGISTRY_LOCK:
        scanner = _SCANNERS.get(owner_service)
        return bool(scanner and scanner.leader and not scanner.stopping.is_set()
                    and time.monotonic() < scanner.lease_expires_at)


def advance(kind, task_id):
    """After commit, attempt local dispatch; the durable scanner handles contention."""
    with _REGISTRY_LOCK:
        scanners = tuple(_SCANNERS.values())
    return any(scanner.advance(kind, task_id) for scanner in scanners)


def local_scanner(owner_service):
    with _REGISTRY_LOCK:
        return _SCANNERS[owner_service]


def service_lifespan(owner_service, contributors=None, *, leadership_changed=None):
    from management_common.feature_contributions import contributions
    hook = "business_tasks.handlers" if owner_service == "Web" else f"business_tasks.handlers.{owner_service}"
    if contributors is None:
        contributors = contributions(hook)
    with _REGISTRY_LOCK:
        handlers = {kind: pair for kind, pair in _HANDLERS.items()
                    if declaration(kind).owner_service == owner_service}
    registration = _LOADING.set(handlers)
    try:
        from management_common.directory.cleanup_store import run_cleanup, expire_cleanup
        cleanup_kind = {"Web": "directory-cleanup.web", "ResourceService": "directory-cleanup.resource",
                        "SocietyService": "directory-cleanup.society", "ExecutionService": "directory-cleanup.execution"}
        register(cleanup_kind[owner_service], run_cleanup, expire_cleanup)
        from management_common.state.deletions import register_handlers as register_deletions
        register_deletions(owner_service)
        for _, register_handlers in contributors:
            register_handlers()
    finally:
        _LOADING.reset(registration)
    with _REGISTRY_LOCK:
        scanner = Scanner(handlers, owner_service, leadership_changed)
        if owner_service in _SCANNERS:
            raise RuntimeError(f"Duplicate task scanner: {owner_service}")
        scanner.start()
        _SCANNERS[owner_service] = scanner

    def stop():
        with _REGISTRY_LOCK:
            if _SCANNERS.get(owner_service) is not scanner:
                return
            del _SCANNERS[owner_service]
        scanner.stop()
    return stop


def web_lifespan(contributors):
    return service_lifespan("Web", contributors)
