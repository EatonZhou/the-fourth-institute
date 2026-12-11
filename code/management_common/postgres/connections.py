"""Physical PostgreSQL sessions, including sessions owned by psycopg_pool."""
from contextlib import contextmanager
import traceback

import psycopg
from psycopg_pool import ConnectionPool
from psycopg_pool.pool import ReturnConnection

from .admission import read_capacity_error


def _release_failed_attempt(error):
    # libpq can have an open socket even though authentication/handshake failed.
    # Drop generator and wait-frame locals while the error is still reportable.
    traceback.clear_frames(error.__traceback__)
    if isinstance(error, psycopg.Error) and error.pgconn is not None:
        error.pgconn.finish()


class PhysicalConnection(psycopg.Connection):
    @classmethod
    def _connect_gen(cls, *args, **kwargs):
        # Clean up each host attempt before psycopg aggregates errors or retries.
        try:
            return (yield from super()._connect_gen(*args, **kwargs))
        except Exception as error:
            _release_failed_attempt(error)
            raise

    @classmethod
    def connect(cls, *args, **kwargs):
        # A pooled session serves several schemas. Identical SQL can return
        # different row types after search_path changes between checkouts.
        kwargs.setdefault("prepare_threshold", None)
        try:
            return super().connect(*args, **kwargs)
        except BaseException as error:
            _release_failed_attempt(error)
            raise

class PortalConnectionPool(ConnectionPool):
    """Immediate checkout for ordinary reads on the shared psycopg pool."""

    def prime_read_capacity(self):
        with self._lock:
            if not self.closed and not self._pool and not self._nconns:
                self._maybe_grow_pool()

    @contextmanager
    def ready_connection(self):
        # psycopg getconn(timeout=0) rejects even a ready connection. Use its
        # ready deque and growth machinery without registering a WaitingClient.
        if not self._lock.acquire(blocking=False):
            raise read_capacity_error()
        try:
            if self.closed:
                raise read_capacity_error()
            connection = self._get_ready_connection(None)
            if connection is None:
                self._maybe_grow_pool()
                raise read_capacity_error()
            connection._pool = self
            self._stats[self._REQUESTS_NUM] += 1
        finally:
            self._lock.release()
        try:
            with connection:
                yield connection
        finally:
            # psycopg uses a reentrant lock to put idle connections back.
            if self._lock.acquire(blocking=False):
                try:
                    self.putconn(connection)
                finally:
                    self._lock.release()
            else:
                self.run_task(ReturnConnection(self, connection, from_getconn=False))
