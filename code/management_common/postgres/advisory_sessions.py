"""Short reuse windows for unlocked advisory sessions. Active locks never queue for a slot."""
from __future__ import annotations

import os
import threading
from contextlib import contextmanager


_IDLE_LIMIT = 2
_REUSE_SECONDS = 5.0


class SessionCache:
    def __init__(self):
        self.lock = threading.Lock()
        self.idle = {}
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


class AdvisorySessions:
    def __init__(self, dsn):
        self.dsn = dsn
        self.retired = False

    def close(self):
        _cache.retire(self)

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
