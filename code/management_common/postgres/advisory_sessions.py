"""Short reuse windows for unlocked advisory sessions. Active locks never queue for a slot."""
from __future__ import annotations

import os
import threading
from contextlib import ExitStack, contextmanager
from weakref import WeakValueDictionary


_IDLE_LIMIT = 2
_REUSE_SECONDS = 5.0


class SessionCache:
    def __init__(self):
        self.lock = threading.Lock()
        self.idle = {}
        self.tasks = WeakValueDictionary()
        self.generation = object()

    def _expire(self, dsn, bucket):
        with self.lock:
            if self.idle.get(dsn) is not bucket:
                return
            del self.idle[dsn]
        for _, connection in bucket:
            connection.close()

    def take(self, dsn):
        with self.lock:
            bucket = self.idle.get(dsn)
            while bucket:
                _, connection = bucket.pop()
                if not connection.closed:
                    return self.generation, connection
            return self.generation, None

    def put(self, owner, generation, connection):
        with self.lock:
            if not owner.retired and generation is self.generation and not connection.closed:
                bucket = self.idle.get(owner.dsn)
                if bucket is None:
                    bucket = []
                    timer = threading.Timer(_REUSE_SECONDS, self._expire, (owner.dsn, bucket))
                    timer.daemon = True
                    timer.start()
                    self.idle[owner.dsn] = bucket
                if len(bucket) < _IDLE_LIMIT:
                    bucket.append((owner, connection))
                    return
        connection.close()

    def retire(self, owner):
        with self.lock:
            owner.retired = True
            bucket = self.idle.get(owner.dsn, [])
            retired = [conn for source, conn in bucket if source is owner]
            bucket[:] = [(source, conn) for source, conn in bucket if source is not owner]
        for connection in retired:
            connection.close()

    def clear(self):
        with self.lock:
            buckets, self.idle = self.idle, {}
            self.generation = object()
        for bucket in buckets.values():
            for _, connection in bucket:
                connection.close()


_cache = SessionCache()


def _after_fork():
    global _cache
    _cache = SessionCache()


if hasattr(os, 'register_at_fork'):
    os.register_at_fork(after_in_child=_after_fork)


def clear_idle_sessions():
    _cache.clear()


class _TaskSession:
    """Only quick try/unlock statements share this session, never task work."""

    def __init__(self, owner, application_name):
        self.stack = ExitStack()
        self.connection = self.stack.enter_context(owner.connection(application_name))
        self.keys = set()
        self.retired = False

    def execute(self, sql, key):
        try:
            return self.connection.execute(sql, (key,)).fetchone()[0]
        except BaseException:
            # The server might have taken the lock. Quarantine the session
            # until its other owners finish, then disconnect instead of caching.
            self.retired = True
            raise

    def drain(self):
        if not self.keys:
            if self.retired:
                self.connection.close()
            self.stack.close()


class _TaskLocks:
    def __init__(self):
        self.lock = threading.Lock()
        self.session = None
        self.held = set()

    def acquire(self, owner, application_name, key):
        with self.lock:
            # PostgreSQL would let the same session take its own lock twice.
            if key in self.held:
                return None
            session = self.session
            if session is None or session.retired:
                self.session = session = _TaskSession(owner, application_name)
            try:
                if session.execute("SELECT pg_try_advisory_lock(%s)", key):
                    session.keys.add(key)
                    self.held.add(key)
                    return session
            finally:
                self._drain(session)
            return None

    def _drain(self, session):
        if not session.keys:
            if self.session is session:
                self.session = None
            session.drain()

    def release(self, session, key):
        with self.lock:
            try:
                if not session.execute("SELECT pg_advisory_unlock(%s)", key):
                    session.retired = True
                    raise RuntimeError("PostgreSQL task lock ownership lost")
            finally:
                session.keys.remove(key)
                self.held.remove(key)
                self._drain(session)


class AdvisorySessions:
    def __init__(self, dsn):
        self.dsn = dsn
        self.retired = False

    def close(self):
        _cache.retire(self)

    @contextmanager
    def try_task_lock(self, key, application_name):
        cache = _cache
        with cache.lock:
            group = cache.tasks.get(self.dsn)
            if group is None:
                cache.tasks[self.dsn] = group = _TaskLocks()
        session = group.acquire(self, application_name, key)
        try:
            yield session is not None
        finally:
            if session is not None and cache is _cache:
                group.release(session, key)

    @contextmanager
    def connection(self, application_name):
        cache = _cache
        generation, connection = cache.take(self.dsn)
        new_session = connection is None
        if new_session:
            from .connections import PhysicalConnection
            connection = PhysicalConnection.connect(
                self.dsn, autocommit=True, connect_timeout=30, application_name=application_name
            )
        try:
            if new_session:
                connection.execute("SET lock_timeout = '90s'")
            yield connection
        except BaseException:
            connection.close()
            raise
        else:
            if cache is _cache:
                cache.put(self, generation, connection)
