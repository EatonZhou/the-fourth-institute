"""One committed PostgreSQL subscription per database and process."""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
import atexit
import hashlib
import logging
import multiprocessing
import os
import socket
import threading
import time
from uuid import uuid4

import psycopg
from psycopg import sql

from management_common.socket_wait import readable_sockets
from management_common.backoff import next_delay
from management_common.postgres.connections import PhysicalConnection
from management_common.postgres.database import pooled_connection

LOG = logging.getLogger(__name__)
CHANNEL = "tfi_changes"
PROBE_SECONDS = 10
PROBE_TIMEOUT = 2
RECONCILE_SECONDS = 60
SLOTS = 65536


def _slot(key):
    return int.from_bytes(hashlib.blake2s(key.encode(), digest_size=2).digest(), "little")


@dataclass(frozen=True)
class Snapshot:
    clock_id: str
    epoch: int
    slots: tuple[tuple[int, int], ...]
    expires: float


class GenerationClock:
    """One writer (the listen thread), many readers including spawned children.

    Aligned native words have one writer. Publish a fresh epoch *before* marking
    a subscription available. Children never own a lock a killed worker could
    strand in its parent. Slots may collide, costing only an extra read.
    """
    def __init__(self):
        ctx = multiprocessing.get_context("spawn")
        self._clock_id = uuid4().hex
        self._slots = ctx.RawArray("Q", SLOTS)
        self._epoch = ctx.RawValue("Q", 0)
        self._valid_until = ctx.RawValue("d", 0)
        self._condition = threading.Condition()

    def __getstate__(self):
        return {**self.__dict__, "_condition": None}

    @property
    def available(self):
        return time.monotonic() < self._valid_until.value

    def _signal(self):
        with self._condition:
            self._condition.notify_all()

    def _reset(self):
        self._valid_until.value = 0
        self._epoch.value += 1
        self._signal()

    def _healthy(self):
        self._valid_until.value = time.monotonic() + PROBE_SECONDS + PROBE_TIMEOUT

    def _receive(self, payload):
        parts = payload.split(":", 2)
        if len(parts) != 3:
            return
        schema, domain, obj = parts
        prefix = f"{schema}:{domain}:"
        # Include the unversioned key. Colons in user keys may cause an
        # extra invalidation but cannot mask a notification.
        keys = {payload, prefix + "*", prefix + obj.rsplit(":", 1)[0]}
        if obj.split(":", 1)[0] == "*":
            keys.add(prefix + "\0")
        for index in {_slot(key) for key in keys}:
            self._slots[index] += 1
        self._signal()

    def snapshot(self, *keys):
        epoch = self._epoch.value
        if not self.available:
            return None
        indices = set()
        for key in keys:
            parts = key.split(":", 2)
            if len(parts) != 3:
                raise ValueError("Expected schema:domain:object")
            indices.update((_slot(key), _slot(":".join(parts[:2]) + ":\0")))
        snap = Snapshot(self._clock_id, epoch, tuple((i, self._slots[i]) for i in sorted(indices)),
                        time.monotonic() + RECONCILE_SECONDS)
        return snap if self.current(snap) else None

    def current(self, token):
        return (token is not None and token.clock_id == self._clock_id and self.available and self._epoch.value == token.epoch
                and time.monotonic() < token.expires
                and all(self._slots[i] == value for i, value in token.slots))

    def wait(self, token, timeout=RECONCILE_SECONDS):
        """Return True when invalidated, False when the caller's timeout expired."""
        end = time.monotonic() + timeout
        while self.current(token):
            remaining = min(end, token.expires, self._valid_until.value) - time.monotonic()
            if remaining <= 0:
                break
            if self._condition is None:  # read worker, no database connection
                time.sleep(min(0.1, remaining))
            else:
                with self._condition:
                    if self.current(token):
                        self._condition.wait(remaining)
        return not self.current(token)


class GenerationCache:
    """Bounded read-through cache. A transaction-owned reader bypasses it."""
    def __init__(self, max_entries=1024):
        if max_entries < 1:
            raise ValueError("A cache needs at least one entry")
        self._limit = max_entries
        self.clear()

    def clear(self):
        # Each load pins its slots. A clear during that load detaches them,
        # so the old result cannot repopulate the new generation.
        self._entries = [None] * self._limit

    def read(self, key, dependencies, load, *, clock=None, in_transaction=False):
        dependencies = tuple(dependencies)
        return self.read_dynamic((key, dependencies), dependencies, load, lambda _: dependencies,
                                 clock=clock, in_transaction=in_transaction)

    def read_dynamic(self, key, guards, load, dependencies_of, *, clock=None, in_transaction=False):
        """Discover object IDs in one load guarded by the source domains.

        The key identifies the query (including its parameters). A notification
        during discovery prevents publishing the value, even for a newly joined ID.
        """
        if in_transaction:
            return load()
        clock = clock or generations()
        slots = self._entries
        index = hash(key) % self._limit
        saved = slots[index]
        if saved is not None and saved[0] == key and clock.current(saved[1]):
            return saved[2]
        before = clock.snapshot(*guards)
        value = load()
        if before is None:
            return value
        token = clock.snapshot(*dependencies_of(value))
        if token is not None and clock.current(before):
            slots[index] = key, token, value
        return value


class _Subscription:
    """A level-triggered selectable mailbox; overflow forces durable resampling."""
    def __init__(self):
        self._reader, self._writer = socket.socketpair()
        self._events = deque()
        self._error = None
        self._lock = threading.Lock()
        self.ready = threading.Event()

    def fileno(self):
        return self._reader.fileno()

    def push(self, event):
        with self._lock:
            if self._error:
                return
            if len(self._events) >= 4096:
                self._fail("Notification subscriber fell behind")
                return
            if not self._events:
                self._writer.sendall(b"x")
            self._events.append(event)

    def _fail(self, message):
        if not self._error:
            if not self._events:
                self._writer.sendall(b"x")
            self._error = message
        self.ready.set()

    def fail(self, message):
        with self._lock:
            self._fail(message)

    def check(self):
        if self._error:
            raise psycopg.OperationalError(self._error)

    def notifies(self, *, timeout, stop_after=None):
        end = time.monotonic() + timeout
        count = 0
        while stop_after is None or count < stop_after:
            if not readable_sockets([self._reader], max(0, end - time.monotonic())):
                break
            with self._lock:
                self.check()
                event = self._events.popleft()
                if not self._events:
                    self._reader.recv(1)
            yield event
            count += 1

    def close(self):
        self._writer.close()
        self._reader.close()


_VERSION_ROWS = {
    "permission.state": ("version", "path_version"),
    "portal_identity.account_revision": ("revision",),
    "directory_lifecycle.directory_dependency_state": ("ready",),
}


def _version_reader(table, columns):
    def read(conn):
        if not conn.execute("SELECT to_regclass(%s) IS NOT NULL", (table,)).fetchone()[0]:
            return None
        projection = sql.SQL(",").join(map(sql.Identifier, columns))
        statement = sql.SQL("SELECT {} FROM {}").format(projection, sql.Identifier(*table.split(".")))
        return tuple(conn.execute(statement).fetchall())
    return read


class _Listener:
    def __init__(self, dsn, *, start=True):
        self.dsn = dsn
        self.clock = GenerationClock()
        self.lock = threading.Lock()
        self.subscribers = {}
        from .registry import physical_name
        self.versions = {physical_name(table): _version_reader(physical_name(table), columns)
                         for table, columns in _VERSION_ROWS.items()}
        self.stopping = threading.Event()
        self.probe_id = uuid4().hex
        self.thread = threading.Thread(target=self._run, daemon=True, name="postgres-state-listener")
        if start:
            self.thread.start()

    @contextmanager
    def subscribe(self, channel, timeout):
        sub = _Subscription()
        with self.lock:
            self.subscribers[sub] = channel
        try:
            if not sub.ready.wait(timeout):
                raise psycopg.OperationalError("Timed out subscribing to notifications")
            sub.check()
            yield sub
        finally:
            with self.lock:
                del self.subscribers[sub]
                sub.close()

    def _channels(self, conn, active):
        with self.lock:
            wanted = {CHANNEL, *self.subscribers.values()}
        for name in wanted - active:
            conn.execute(sql.SQL("LISTEN {}").format(sql.Identifier(name)))
        for name in active - wanted:
            conn.execute(sql.SQL("UNLISTEN {}").format(sql.Identifier(name)))
        with self.lock:
            for sub, name in self.subscribers.items():
                if name in wanted:
                    sub.ready.set()
        return wanted

    def _versions(self):
        with self.lock:
            readers = tuple(self.versions.items())
        if not readers:
            return {}
        with pooled_connection(self.dsn, timeout=2) as reader:
            reader.execute("SET TRANSACTION READ ONLY")
            reader.execute("SET LOCAL statement_timeout = '2s'")
            return {name: read(reader) for name, read in readers}

    def _session(self, conn):
        active = self._channels(conn, set())
        versions = self._versions()
        self.clock._reset()
        self.clock._healthy()
        probe_at = time.monotonic() + PROBE_SECONDS
        verify_at = time.monotonic() + RECONCILE_SECONDS
        probe = None
        while not self.stopping.is_set():
            active = self._channels(conn, active)
            now = time.monotonic()
            if now >= probe_at:
                if probe:
                    raise psycopg.OperationalError("PostgreSQL notification probe timed out")
                probe = "probe:" + self.probe_id
                conn.execute("SELECT pg_notify(%s,%s)", (CHANNEL, probe))
                probe_at = now + PROBE_TIMEOUT
            for event in conn.notifies(timeout=0.25, stop_after=256):
                if event.channel == CHANNEL:
                    if event.payload == probe:
                        self.retry_delay = 1
                        self.clock._healthy()
                        probe = None
                        probe_at = time.monotonic() + PROBE_SECONDS
                    if event.payload.startswith("probe:") and event.payload.count(":") == 1:
                        continue
                    self.clock._receive(event.payload)
                with self.lock:
                    for sub, channel in self.subscribers.items():
                        if channel == event.channel:
                            sub.push(event)
            if time.monotonic() >= verify_at:
                current = self._versions()
                if current != versions:
                    self.clock._reset()
                    self.clock._healthy()
                versions = current
                verify_at = time.monotonic() + RECONCILE_SECONDS

    def _run(self):
        self.retry_delay = 1
        while not self.stopping.is_set():
            try:
                with PhysicalConnection.connect(self.dsn, autocommit=True, application_name="portal-state-listener",
                                     connect_timeout=2, keepalives_idle=10, keepalives_interval=5,
                                     keepalives_count=3, options="-c statement_timeout=2000") as conn:
                    self._session(conn)
            except Exception as exc:
                LOG.warning("PostgreSQL change listener interrupted (%s)", type(exc).__name__)
            finally:
                self.clock._reset()
                with self.lock:
                    for sub in self.subscribers:
                        sub.fail("PostgreSQL change subscription interrupted")
            self.stopping.wait(self.retry_delay)
            self.retry_delay = next_delay(self.retry_delay, 30)


_listeners = {}
_read_clock = None


def _after_fork():
    global _listeners, _read_clock
    _listeners = {}
    _read_clock = None


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)


def _shutdown_listener(listener, owner):
    # Forked workers inherit exit callbacks, but never the parent's listener.
    if os.getpid() == owner:
        listener.stopping.set()
        listener.thread.join(timeout=3)


def _listener(dsn):
    if _read_clock is not None:
        raise RuntimeError("Read workers inherit the parent's clock")
    if dsn is None:
        from management_common.portal.database import portal_database_url
        dsn = portal_database_url()
    listener = _listeners.get(dsn)
    if listener is None:
        candidate = _Listener(dsn, start=False)
        listener = _listeners.setdefault(dsn, candidate)
        if listener is candidate:
            try:
                listener.thread.start()
                atexit.register(_shutdown_listener, listener, os.getpid())
            except BaseException:
                _listeners.pop(dsn, None)
                raise
    return listener


def generations(dsn=None):
    return _read_clock if _read_clock is not None else _listener(dsn).clock


def bind_read_worker(clock):
    global _read_clock
    _read_clock = clock


def subscribe(dsn, channel, *, connect_timeout=3):
    return _listener(dsn).subscribe(channel, connect_timeout)
