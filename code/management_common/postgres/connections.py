"""Physical PostgreSQL sessions, including sessions owned by psycopg_pool."""
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
import threading
import time
import traceback

import psycopg
from psycopg_pool import ConnectionPool
from psycopg_pool.pool import ReturnConnection

from .admission import permit, read_capacity_error, read_checkout, wait_for_read
from .commit_observation import needs_commit_evidence, transaction_exit


def _release_failed_attempt(error):
    # libpq can have an open socket even though authentication/handshake failed.
    # Drop generator and wait-frame locals while the error is still reportable.
    traceback.clear_frames(error.__traceback__)
    if isinstance(error, psycopg.Error) and error.pgconn is not None:
        error.pgconn.finish()


class PhysicalConnection(psycopg.Connection):
    # Fresh sessions already have the DSN's defaults. None means that a
    # borrower may have changed session settings and a reset is required.
    _portal_profile = (False, None, False)
    _portal_local_schema = None

    @property
    def domain_read_only(self):
        # PostgreSQL reports this setting to libpq, including changes made
        # inside functions. Never infer it from a cached profile or SQL text.
        return self.pgconn.parameter_status(b"default_transaction_read_only") == b"on"

    @property
    def can_pipeline_statement(self):
        # A plain BEGIN is equivalent to the driver's BEGIN only when the
        # caller has not selected any other transaction characteristics.
        return (self.cursor_factory is DomainCursor and psycopg.Pipeline.is_supported()
                and not self.pgconn.pipeline_status and self.isolation_level is None
                and self.read_only is None and self.deferrable is None)

    def commit(self):
        # Explicit commit and the pool's implicit commit both come through
        # here. No probe at checkout return after an already closed boundary.
        if self.pgconn.transaction_status == psycopg.pq.TransactionStatus.INTRANS and needs_commit_evidence():
            with transaction_exit(self, self._commit_on_exit()):
                pass
        else:
            super().commit()

    @contextmanager
    def _commit_on_exit(self):
        yield
        super().commit()

    @contextmanager
    def transaction(self, savepoint_name=None, force_rollback=False):
        tx = super().transaction(savepoint_name, force_rollback)
        if self._portal_local_schema is not None:
            tx = self._schema_savepoint(tx)
        # Check at entry, not when the context manager is constructed. Only
        # the outer transaction commits. A savepoint may still roll back.
        # Dedicated LISTEN and advisory-lock sessions are outside the pool.
        if (not force_rollback and not self.read_only and needs_commit_evidence()
                and getattr(self, "_pool", None) is not None
                and self.pgconn.transaction_status == psycopg.pq.TransactionStatus.IDLE):
            tx = transaction_exit(self, tx)
        with tx as block:
            yield block

    @contextmanager
    def _schema_savepoint(self, tx):
        try:
            with tx as block:
                yield block
        finally:
            # SET LOCAL can be undone by ROLLBACK TO SAVEPOINT, including
            # psycopg's force_rollback. Rebind on the next enlisted statement.
            self._portal_local_schema = ""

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
        # PostgreSQL can refuse a new session during a short connection
        # burst. Only retry admission, before any caller statement can run.
        deadline = time.monotonic() + min(3.0, float(kwargs.get("connect_timeout") or 3))
        for delay in (0.15, 0.4, 0.9, None):
            try:
                return super().connect(*args, **kwargs)
            except BaseException as error:
                _release_failed_attempt(error)
                # libpq may expose a startup FATAL without its SQLSTATE.
                if (delay is None or time.monotonic() + delay >= deadline
                        or not isinstance(error, psycopg.OperationalError)
                        or not (error.sqlstate == "53300" or "too many clients already" in str(error))):
                    raise
                time.sleep(delay)


class DomainCursor(psycopg.Cursor):
    """Invalidate cached settings on explicit changes within a domain."""

    def _check_settings(self, query):
        # Command status only describes the first result. A script or
        # set_config(..., false) can change the session even when it says
        # SELECT. The schema switch used by atomic transactions is local.
        text = query if isinstance(query, str) else None
        if text is None or ";" in text.rstrip().rstrip(";") or (
                "set_config" in text.lower() and text != "SELECT set_config('search_path', %s, true)"):
            self.connection._portal_profile = None

    def execute(self, query, *args, **kwargs):
        self._check_settings(query)
        result = super().execute(query, *args, **kwargs)
        self.check_status(query)
        return result

    def check_status(self, query):
        """Pipelined autocommit results become available at Sync."""
        status = self.pgresult.command_status if self.pgresult is not None else None
        if status in (b"SET", b"RESET", b"DISCARD ALL"):
            # SET LOCAL and SET TRANSACTION expire at the transaction boundary.
            if not isinstance(query, str) or not query.strip().upper().startswith(
                ("SET LOCAL ", "SET TRANSACTION ")
            ) or ";" in query:
                self.connection._portal_profile = None
        # A script, local setting or rollback can change the active domain
        # without changing the session defaults.
        if self.connection._portal_local_schema is not None and (
            not status or not status.startswith((b"SELECT ", b"INSERT ", b"UPDATE ", b"DELETE ", b"MERGE "))
            or not isinstance(query, str) or ";" in query or "set_config" in query.lower()
        ):
            self.connection._portal_local_schema = ""

    def executemany(self, query, *args, **kwargs):
        self._check_settings(query)
        if self.connection._portal_local_schema is not None:
            self.connection._portal_local_schema = ""
        return super().executemany(query, *args, **kwargs)


_preferred_session = ContextVar("postgres_preferred_session", default=None)


class PortalConnectionPool(ConnectionPool):
    """Share physical slots without queuing reads behind driver maintenance."""

    def close(self, timeout=5.0):
        try:
            super().close(timeout=timeout)
        finally:
            # An outstanding borrower need not return before shutdown.
            if hasattr(self, "_returned"):
                self._returned.set()

    def reconnect_failed(self):
        # The driver abandoned a connection attempt and released a growth slot.
        self._returned.set()
        super().reconnect_failed()

    def _add_to_pool(self, conn):
        super()._add_to_pool(conn)
        # Most returns need no notification. An asynchronous return or pool
        # warmup can temporarily occupy a slot outside the admission counters.
        if not self._returned.is_set():
            self._returned.set()

    def _start_initial_tasks(self):
        self._returned = threading.Event()
        self._returned.set()
        # On the first read, reserve free capacity for the requesting reader.
        # Normal pool maintenance still starts; successful growth fills the minimum.
        if read_checkout.get():
            self._nconns = 0
        super()._start_initial_tasks()

    @contextmanager
    def checkout(self, profile, timeout):
        """Prefer an already configured session without reserving capacity."""
        with ExitStack() as stack:
            token = _preferred_session.set(profile)
            try:
                checkout = self.ready_connection(timeout=timeout) if read_checkout.get() else self.connection(timeout=timeout)
                connection = stack.enter_context(checkout)
            finally:
                _preferred_session.reset(token)
            yield connection

    def _get_ready_connection(self, timeout):
        # Both checkout paths call this with the pool lock held. Pick the
        # oldest match among *idle* connections only. Preserve the order of
        # the others, the driver's timeout, idle accounting and waiter queue.
        requested = _preferred_session.get()
        if requested is None or len(self._pool) < 2:
            return super()._get_ready_connection(timeout)
        # Reuse an independent borrower's session before evicting another
        # domain's settings. It still has to be reset before reuse.
        preferred = requested if requested[0] else None
        if self._pool[0]._portal_profile != preferred:
            for i, candidate in enumerate(self._pool):
                if candidate._portal_profile == preferred:
                    del self._pool[i]
                    self._pool.appendleft(candidate)
                    break
        return super()._get_ready_connection(timeout)

    @contextmanager
    def ready_connection(self, *, timeout=None):
        # Reserve an idle connection or growth slot atomically. If all slots
        # are still in use, wait outside the lock, never in the driver queue.
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            remaining = None if deadline is None else max(0, deadline - time.monotonic())
            with permit(self._lock, stage="pool_lock", timeout=remaining):
                if self.closed:
                    raise read_capacity_error("pool_closed")
                connection = self._get_ready_connection(None)
                if connection is not None or self._nconns < self.max_size:
                    if connection is None:
                        self._nconns += 1
                    else:
                        connection._pool = self
                    self._stats[self._REQUESTS_NUM] += 1
                    break
                self._returned.clear()
            remaining = None if deadline is None else deadline - time.monotonic()
            wait_for_read(self._returned.wait, "physical_slot", remaining)
        if connection is None:
            try:
                connection = self._connect(timeout=3)
            except BaseException:
                with self._lock:
                    self._nconns -= 1
                    self._returned.set()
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
