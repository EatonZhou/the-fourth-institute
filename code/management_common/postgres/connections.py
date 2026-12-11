"""Physical PostgreSQL sessions, including sessions owned by psycopg_pool."""
from contextlib import contextmanager
import traceback

import psycopg
from psycopg_pool import ConnectionPool
from psycopg_pool.pool import ReturnConnection

from .admission import read_capacity_error, read_checkout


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

    def _start_initial_tasks(self):
        # On the first read, reserve free capacity for the requesting reader.
        # Normal pool maintenance still starts; successful growth fills the minimum.
        if read_checkout.get():
            self._nconns = 0
        super()._start_initial_tasks()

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
                if self._nconns >= self.max_size:
                    raise read_capacity_error()
                self._nconns += 1
            else:
                connection._pool = self
            self._stats[self._REQUESTS_NUM] += 1
        finally:
            self._lock.release()
        if connection is None:
            try:
                connection = self._connect(timeout=3)
            except BaseException:
                with self._lock:
                    self._nconns -= 1
                    if not self.closed and (self._waiting or self._nconns < self.min_size):
                        self._maybe_grow_pool()
                raise
            with self._lock:
                if self._nconns < self.min_size and not self.closed:
                    self._maybe_grow_pool()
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
