from __future__ import annotations
from management_common.runtime_configuration import configuration

import os
import logging
import re
import threading
import time
import weakref
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from functools import lru_cache
from typing import Any, TypeVar
from urllib.parse import urlsplit, urlunsplit

from management_common.backoff import next_delay
from .admission import permit, read_checkout, read_diagnostics
from .commit_observation import execute_statement, observe_batch
from .advisory_sessions import AdvisorySessions, clear_idle_sessions


T = TypeVar("T")
_AFTER_COMMIT: ContextVar[dict] = ContextVar("database_after_commit", default={})


_IDENTIFIER = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


class _SharedPool:
    __slots__ = ("pool", "references", "limits", "minimums", "capacity")

    def __init__(self, pool: Any, minimum: int) -> None:
        self.pool = pool
        self.capacity = threading.Semaphore(pool.max_size)
        self.references = 1
        self.minimums = Counter([minimum])
        self.limits = weakref.WeakValueDictionary()


# Starting psycopg workers may run a database owner's weakref finalizer on
# the new thread. Finalizers must be able to acquire the registry meanwhile.
_POOL_CREATION_LOCK = threading.Lock()
_POOL_REGISTRY_LOCK = threading.RLock()
_POOL_REGISTRY: dict[tuple[int, str], _SharedPool] = {}


def pool_diagnostics() -> dict:
    """Numeric ownership/capacity counters; never expose DSNs or parameters."""
    with _POOL_REGISTRY_LOCK:
        records = [(shared.references, shared.pool)
                   for key, shared in _POOL_REGISTRY.items() if key[0] == os.getpid()]
    pools = []
    for references, pool in records:
        stats = pool.get_stats()
        pools.append({'schema': 'shared', 'owners': references,
                      'closed': bool(pool.closed),
                      'stats': {key: value for key, value in stats.items() if type(value) is int}})
    return {'pool_count': len(pools), 'pools': pools, 'read_admission': read_diagnostics()}


def close_all_database_pools() -> None:
    """Close every PostgreSQL pool owned by the current process.

    This is primarily a deterministic teardown hook for isolated test runs.
    Service code should continue to close its individual database objects.
    """

    process_id = os.getpid()
    with _POOL_CREATION_LOCK, _POOL_REGISTRY_LOCK:
        pools = {
            shared.pool
            for key, shared in list(_POOL_REGISTRY.items())
            if key[0] == process_id
        }
        for key in [key for key in _POOL_REGISTRY if key[0] == process_id]:
            del _POOL_REGISTRY[key]
    _raw_owner.cache_clear()
    clear_idle_sessions()
    for pool in pools:
        pool.close()


class PostgresRow:
    """A psycopg row supporting positional and named field access.

    Portal stores use both ``row[0]`` and ``row["name"]``; a few also copy rows
    with ``tuple(row)`` or ``dict(row)``.  The database boundary provides that
    stable row contract.
    """

    __slots__ = ("_columns", "_index", "_values")

    def __init__(self, columns: tuple[str, ...], values: Sequence[object], *, _index=None) -> None:
        self._columns = columns
        self._index = _index if _index is not None else {name: offset for offset, name in enumerate(columns)}
        self._values = tuple(values)

    def __getitem__(self, key: int | str | slice) -> Any:
        if isinstance(key, str):
            return self._values[self._index[key]]
        return self._values[key]

    def __iter__(self):
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, PostgresRow):
            return self._columns == other._columns and self._values == other._values
        if isinstance(other, (tuple, list)):
            return self._values == tuple(other)
        return NotImplemented

    def __repr__(self) -> str:
        return f"PostgresRow({dict(self)!r})"

    def keys(self) -> list[str]:
        return list(self._columns)


def row_values(row):
    """Return SELECT fields in order for psycopg tuple, dict and Portal rows."""
    return tuple(row.values()) if isinstance(row, dict) else tuple(row)


def statement_batch(connection):
    """Send consecutive commands together. Fetch results only after exiting.

    Each command retains its own READ COMMITTED snapshot, including the
    command following a lock wait. The caller owns the transaction.
    """
    psycopg, _, _ = _postgres_modules()
    raw = getattr(connection, "raw", connection)
    return raw.pipeline() if psycopg.Pipeline.is_supported() else nullcontext()


def row_mapping(cursor, row):
    if row is None:
        return None
    if isinstance(row, tuple):
        return dict(zip((column.name for column in cursor.description), row))
    return dict(row)


def _portal_row_factory(cursor: Any):
    # All rows of this result share one projection, including the last
    # position of any duplicate column names.
    columns = tuple(column.name for column in cursor.description or ())
    index = {name: offset for offset, name in enumerate(columns)}

    def make_row(values: Sequence[object]) -> PostgresRow:
        return PostgresRow(columns, values, _index=index)

    return make_row


def _display_dsn(dsn: str) -> str:
    parsed = urlsplit(dsn)
    if not parsed.scheme:
        return "postgresql"
    hostname = parsed.hostname or "local-socket"
    netloc = hostname
    if parsed.username:
        netloc = f"{parsed.username}@{netloc}"
    if parsed.port:
        netloc = f"{netloc}:{parsed.port}"
    # Connection query parameters can contain credentials (for example TLS
    # key paths or provider-specific tokens), so diagnostic names omit them.
    return urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))


def _postgres_modules():
    try:
        import psycopg
        from .pool import DomainConnectionPool
    except ImportError as exc:  # pragma: no cover - exercised by deployment checks
        raise RuntimeError(
            "PostgreSQL Lineage storage requires psycopg[binary,pool]"
        ) from exc
    return psycopg, _portal_row_factory, DomainConnectionPool


class PostgresConnection:
    backend = "postgresql"

    def __init__(self, connection: Any) -> None:
        self.raw = connection

    @property
    def in_transaction(self) -> bool:
        psycopg, _row_factory, _pool = _postgres_modules()
        return self.raw.info.transaction_status != psycopg.pq.TransactionStatus.IDLE

    def execute(
        self,
        statement: str,
        parameters: Sequence[object] | None = None,
        *,
        prepare: bool | None = None,
    ) -> Any:
        # prepare=False keeps a statement from being prepared, so PostgreSQL
        # plans it for its actual parameters every time.
        return execute_statement(self.raw, statement, tuple(parameters or ()), prepare)

    def executemany(
        self,
        statement: str,
        parameters: Sequence[Sequence[object]],
    ) -> None:
        # psycopg exposes executemany() on Cursor, not Connection.  Portal
        # stores use this only for batched mutations and do not consume a
        # result cursor.
        if isinstance(parameters, Sequence) and not parameters:
            return
        with observe_batch(self.raw), self.raw.cursor() as cursor:
            cursor.executemany(
                statement,
                parameters,
            )

    def executescript(self, script: str) -> None:
        # PostgreSQL accepts a multi-statement simple query when no parameters
        # are present.
        with observe_batch(self.raw):
            self.raw.execute(script, prepare=False)

    def commit(self) -> None:
        self.raw.commit()

    def rollback(self) -> None:
        self.raw.rollback()

    def close(self) -> None:
        # Pool ownership stays with PostgresDatabase; a logical connection does
        # not own the shared process pool.
        return None


_CURRENT_CONNECTIONS: ContextVar[
    dict[tuple[str, str, str], PostgresConnection] | None
] = ContextVar("postgres_current_connections", default=None)


def _after_fork():
    global _POOL_CREATION_LOCK, _POOL_REGISTRY_LOCK
    # A parent worker may have held either lock when this child was forked.
    # The PID-keyed registry keeps inherited libpq handles out of child use.
    _POOL_CREATION_LOCK = threading.Lock()
    _POOL_REGISTRY_LOCK = threading.RLock()
    _CURRENT_CONNECTIONS.set(None)
    _AFTER_COMMIT.set({})


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)


class _SchemaConnection(PostgresConnection):
    """Schema-bound statements on a connection shared by an atomic transaction."""

    def __init__(self, raw: Any, schema: str) -> None:
        super().__init__(raw)
        self.schema = schema

    def _activate(self) -> None:
        if self.raw._portal_local_schema != self.schema:
            self.raw.execute("SELECT set_config('search_path', %s, true)", (self.schema,))
            self.raw._portal_local_schema = self.schema

    def execute(self, statement, parameters=None, *, prepare=None):
        self._activate()
        return super().execute(statement, parameters, prepare=prepare)

    def executemany(self, statement, parameters):
        self._activate()
        return super().executemany(statement, parameters)

    def executescript(self, script):
        self._activate()
        return super().executescript(script)


@contextmanager
def _owned_transaction(keys, checkout):
    # All schemas enlisted in one physical transaction share its commit effects.
    callbacks = []
    token = _AFTER_COMMIT.set({**_AFTER_COMMIT.get(), **dict.fromkeys(keys, callbacks)})
    completed = False
    try:
        with checkout as connection:
            raw = getattr(connection, "raw", connection)
            with raw.transaction():
                yield connection
                # psycopg suppresses an explicit Rollback. PostgreSQL also
                # accepts COMMIT on an aborted transaction as a rollback.
                # Neither outcome may dispatch post-commit effects.
                completed = raw.info.transaction_status.name == "INTRANS"
    finally:
        _AFTER_COMMIT.reset(token)
    if not completed:
        return
    for callback in callbacks:
        try:
            callback()
        except Exception:
            logging.getLogger(__name__).exception("Post-commit notification failed")


@contextmanager
def atomic_transaction(*databases: PostgresDatabase) -> Iterator[None]:
    """Commit domain stores in the same database as one physical transaction.

    Owners retain their schemas and normal store methods. Initialization must
    precede this scope; unrelated existing transactions cannot be enlisted.
    """
    if not databases or len({db.dsn for db in databases}) != 1:
        raise ValueError("Atomic transactions require domains in one database")
    active = dict(_CURRENT_CONNECTIONS.get() or {})
    keys = [db.transaction_key for db in databases]
    if any(key in active for key in keys):
        raise RuntimeError("Start the atomic transaction before domain operations")
    for db in databases:
        db._connection_pool()
    with _owned_transaction(keys, databases[0]._domain_checkout()) as raw:
        active.update({key: _SchemaConnection(raw, key[1]) for key in keys})
        token = _CURRENT_CONNECTIONS.set(active)
        raw._portal_local_schema = databases[0].schema
        try:
            yield
        finally:
            raw._portal_local_schema = None
            _CURRENT_CONNECTIONS.reset(token)


def _release_pool(key, pool, minimum):
    if key[0] != os.getpid():
        return
    with _POOL_REGISTRY_LOCK:
        shared = _POOL_REGISTRY.get(key)
        if shared is None or shared.pool is not pool:
            return
        shared.references -= 1
        shared.minimums[minimum] -= 1
        if not shared.minimums[minimum]:
            del shared.minimums[minimum]
        if shared.references:
            remaining = max(shared.minimums)
            if remaining < pool.min_size:
                pool.resize(remaining, pool.max_size)
            return
        del _POOL_REGISTRY[key]
    pool.close()


def _select_session(connection, profile, row_factory, autocommit):
    # Bind settings outside the caller's transaction: commit/rollback during a
    # checkout must preserve its schema. Raw callers get the DSN's own defaults.
    connection.row_factory = row_factory
    # These driver settings are independent of server-side RESET ALL.
    if connection.isolation_level is not None:
        connection.isolation_level = None
    if connection.read_only is not None:
        connection.read_only = None
    if connection.deferrable is not None:
        connection.deferrable = None
    domain_settings, schema, read_only = profile
    previous = connection._portal_profile
    if previous != profile or (domain_settings and read_only != connection.domain_read_only):
        from .connections import DomainCursor

        psycopg, _, _ = _postgres_modules()
        connection.cursor_factory = DomainCursor if domain_settings else psycopg.Cursor
        connection.autocommit = True
        statements = []
        # A pristine connection doesn't need a server reset.
        if previous is None or (previous[0] and not domain_settings):
            statements.append("RESET ALL")
        if domain_settings and (previous is None or not previous[0]):
            statements.extend(("SET timezone = 'UTC'", "SET lock_timeout = '30s'",
                               "SET statement_timeout = '360s'", "SET jit = off"))
        # Autocommit bypasses psycopg's BEGIN characteristics. Bind the
        # server default with the schema, including on a reused session.
        if read_only:
            if previous is None or not connection.domain_read_only:
                statements.append("SET default_transaction_read_only = on")
        elif domain_settings and previous is not None and connection.domain_read_only:
            statements.append("RESET default_transaction_read_only")
        if schema is not None:
            statements.append("SET search_path TO {}")
        elif not statements:
            statements.append("RESET search_path")
        command = psycopg.sql.SQL("; ".join(statements))
        if schema is not None:
            command = command.format(psycopg.sql.Identifier(schema))
        try:
            connection.execute(command, prepare=False)
        except BaseException:
            connection.close()
            raise
        connection._portal_profile = profile
    if connection.autocommit != autocommit:
        connection.autocommit = autocommit


@contextmanager
def _read_only_transaction(raw, *, repeatable=False):
    """Bind READ ONLY in BEGIN, including on an idle borrowed connection."""
    psycopg, _, _ = _postgres_modules()
    previous = raw.isolation_level, raw.read_only
    try:
        if repeatable:
            raw.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        raw.read_only = True
        with raw.transaction():
            yield
    finally:
        if not raw.closed:
            if raw.info.transaction_status == psycopg.pq.TransactionStatus.IDLE:
                raw.isolation_level, raw.read_only = previous
            else:
                # Failed transaction cleanup: never return an ambiguous session.
                raw.close()


def has_enlisted_connection(*schemas):
    """Composite readers must not publish state derived from a caller's transaction."""
    active = _CURRENT_CONNECTIONS.get() or {}
    return any(key[1] in schemas for key in active) if schemas else bool(active)


class _PoolOwner:
    """A reference to the process pool and a concurrency bound for this caller."""

    def __init__(self, dsn, scope, min_size=None, max_size=None):
        self.dsn = dsn
        self._scope = scope
        read_worker = configuration().society_read_worker
        self._read_worker = read_worker
        configured_max = configuration().postgres_pool_size
        # Service processes can run 32 concurrent requests with multiple domain
        # transactions per request. The process ceiling is separate from any
        # smaller per-domain checkout limit supplied by its owner.
        selected_min = 0 if min_size is None else min_size
        selected_max = configured_max if max_size is None else max_size
        # Projection processes execute one read at a time. Apply their limit
        # after the domain factory's explicit size, which otherwise bypasses it.
        if read_worker:
            selected_min = min(selected_min, 1)
            selected_max = 2
        self._min_size = max(0, int(selected_min))
        self._max_size = max(1, self._min_size, int(selected_max))
        self._process_max = 2 if read_worker else max(1, configured_max, self._min_size)
        self._max_idle = float(
            configuration().postgres_pool_idle
        )
        if self._max_idle <= 0:
            raise ValueError("PostgreSQL pool max idle seconds must be positive")
        instance = re.sub(
            r"[^a-zA-Z0-9_.-]+",
            "-",
            configuration().deployment,
        ).strip("-") or "portal"
        self._instance = instance
        self._owner_lock = (os.getpid(), threading.RLock())
        self._pool: Any = None
        self._pool_pid = 0
        self._pool_finalizer = None
        self._checkout_resources = None

    @property
    def _pool_lock(self):
        pid = os.getpid()
        if self._owner_lock[0] != pid:
            with permit(_POOL_REGISTRY_LOCK, stage="registry_lock"):
                if self._owner_lock[0] != pid:
                    self._owner_lock = (pid, threading.RLock())
        return self._owner_lock[1]

    @property
    def _application_name(self):
        role = "read" if self._read_worker else "pool"
        return f"tfi:{self._instance}:{role}:{os.getpid()}"[:63]

    def _connection_pool(self) -> Any:
        process_id = os.getpid()
        with permit(self._pool_lock, stage="owner_lock"):
            if self._pool is not None:
                if self._pool_pid == process_id and not self._pool.closed:
                    return self._pool
                self._pool_finalizer()
                self._pool = None
            key = (process_id, self.dsn)
            with permit(_POOL_CREATION_LOCK, stage="creation_lock"):
                with permit(_POOL_REGISTRY_LOCK, stage="registry_lock"):
                    shared = _POOL_REGISTRY.get(key)
                    if shared is not None:
                        if self._min_size > shared.pool.min_size:
                            old_max = shared.pool.max_size
                            shared.pool.resize(self._min_size, max(old_max, self._min_size))
                            if shared.pool.max_size > old_max:
                                shared.capacity.release(shared.pool.max_size - old_max)
                        shared.minimums[self._min_size] += 1
                        shared.references += 1
                if shared is None:
                    from .connections import PhysicalConnection
                    _psycopg, row_factory, ConnectionPool = _postgres_modules()
                    pool = ConnectionPool(
                        conninfo=self.dsn,
                        min_size=self._min_size,
                        max_size=self._process_max,
                        # A projection worker runs one request at a time, but
                        # may still need an independent nested transaction.
                        # Give burst capacity a shorter window than the hot
                        # sessions used between requests.
                        max_idle=min(self._max_idle, 5.0 if self._read_worker else 15.0),
                        warm_size=1 if self._read_worker else 2,
                        warm_idle=self._max_idle,
                        timeout=90.0,
                        reconnect_timeout=900.0,
                        kwargs={
                            "row_factory": row_factory,
                            "application_name": self._application_name,
                        },
                        connection_class=PhysicalConnection,
                        open=True,
                        name=f"portal-{process_id}",
                    )
                    try:
                        if not read_checkout.get():
                            pool.wait(timeout=45.0)
                    except BaseException:
                        # A failed acquisition must not leave an unregistered
                        # pool's workers and connections alive.
                        pool.close()
                        raise
                    shared = _SharedPool(pool, self._min_size)
                    try:
                        with permit(_POOL_REGISTRY_LOCK, stage="registry_lock"):
                            _POOL_REGISTRY[key] = shared
                    except BaseException:
                        pool.close()
                        raise
                # Identically configured owners of one schema retain their bound.
                # A weak value disappears with the last domain owner.
                limit_key = (self._scope, self._max_size)
                limit = shared.limits.get(limit_key)
                if limit is None:
                    limit = threading.BoundedSemaphore(self._max_size)
                    shared.limits[limit_key] = limit

            self._pool = shared.pool
            self._pool_pid = process_id
            self._pool_finalizer = weakref.finalize(self, _release_pool, key, shared.pool, self._min_size)
            self._pool_finalizer.atexit = False
            self._checkout_resources = process_id, shared.pool, limit, shared.capacity
            return self._pool

    @contextmanager
    def _checkout(self, *, autocommit=False, timeout=None, row_factory, schema, domain_settings, read_only=False):
        resources = self._checkout_resources
        if resources is None or resources[0] != os.getpid() or resources[1].closed:
            with permit(self._pool_lock, stage="owner_lock"):
                self._connection_pool()
                resources = self._checkout_resources
        _, pool, limit, capacity = resources
        # A nested checkout can hold a transaction needed by another borrower.
        # Keep the driver's deadlock escape for that case only. Ordinary callers
        # do not have a deadline for waiting on domain or process capacity.
        if timeout is None and has_enlisted_connection():
            timeout = pool.timeout
        deadline = None if timeout is None else time.monotonic() + timeout

        def remaining():
            return None if deadline is None else max(0, deadline - time.monotonic())

        with permit(limit, stage="domain_limit", timeout=timeout, pool=pool), permit(
                capacity, stage="process_limit", timeout=remaining(), pool=pool):
            profile = (domain_settings, schema, read_only)
            with pool.checkout(profile, timeout=remaining()) as raw:
                _select_session(raw, profile, row_factory, autocommit)
                try:
                    yield raw
                finally:
                    if not domain_settings:
                        # Independent raw callers can change session settings.
                        raw._portal_profile = None

    def close(self):
        with self._pool_lock:
            if self._pool_finalizer is not None:
                self._pool_finalizer()
                self._pool_finalizer = None
            self._pool = None
            self._checkout_resources = None


class PostgresDatabase(_PoolOwner):
    """Process-safe PostgreSQL transaction boundary for one data-domain schema."""

    backend = "postgresql"

    def __init__(
        self,
        dsn: str,
        *,
        schema: str,
        transaction_owner: str = "",
        min_size: int | None = None,
        max_size: int | None = None,
    ) -> None:
        self.dsn = str(dsn).strip()
        if not self.dsn:
            raise ValueError("PostgreSQL DSN is required")
        clean_schema = str(schema or "").strip()
        if not _IDENTIFIER.fullmatch(clean_schema):
            raise ValueError(f"Invalid PostgreSQL schema: {schema!r}")
        self.schema = clean_schema
        # Different owners may share physical tables without inheriting one another's
        # transaction or after-commit queue (e.g. a durable filesystem journal).
        self.transaction_key = (self.dsn, self.schema, transaction_owner)
        self.identity = f"{self.dsn}#{self.schema}"
        self.display_name = f"{_display_dsn(self.dsn)}#{self.schema}"
        super().__init__(self.dsn, self.schema, min_size, max_size)
        self._advisory_sessions = AdvisorySessions(self.dsn)

    def _domain_checkout(self, *, autocommit=False, read_only=False):
        return self._checkout(schema=self.schema, domain_settings=True,
                              row_factory=_portal_row_factory, autocommit=autocommit, read_only=read_only)

    def _current_connection(self) -> PostgresConnection | None:
        current = _CURRENT_CONNECTIONS.get()
        return None if current is None else current.get(self.transaction_key)

    @contextmanager
    def install_schema(self) -> Iterator[PostgresConnection]:
        """Install this schema and its owner's declarations at explicit startup.

        Schema creation and the caller's DDL share one transaction and one
        database-wide schema lock. Callers supply idempotent current DDL; no
        process-local readiness flag, migration hook or retry hides failures.
        Ordinary connections never invoke this installation boundary.
        """
        if self._current_connection() is not None:
            raise RuntimeError("Install schemas before starting domain transactions")
        psycopg, _row_factory, _pool = _postgres_modules()
        with self.transaction() as connection:
            # Derive the key from the requested name, not current_schema(),
            # which is NULL before a fresh schema has been installed.
            connection.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                ("portal:schema:" + self.schema,),
            )
            connection.execute(
                psycopg.sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(
                    psycopg.sql.Identifier(self.schema)
                )
            )
            yield connection

    @contextmanager
    def _connection(self, *, autocommit: bool = False, read_only: bool = False) -> Iterator[PostgresConnection]:
        current = self._current_connection()
        if current is not None:
            # A live transaction owns its mode. Between autocommit statements
            # a nested writer can borrow the same session and restore it.
            raw = current.raw
            if current.in_transaction or not raw.autocommit or read_only == raw.domain_read_only:
                yield current
                return
            previous = (True, self.schema, raw.domain_read_only)
            _select_session(raw, (True, self.schema, read_only), _portal_row_factory, True)
            try:
                yield current
            finally:
                if not raw.closed and not current.in_transaction:
                    _select_session(raw, previous, _portal_row_factory, True)
            return
        with self._domain_checkout(autocommit=autocommit, read_only=read_only) as raw:
            with self.using_connection(PostgresConnection(raw)) as connection:
                yield connection

    @contextmanager
    def using_connection(self, connection: PostgresConnection) -> Iterator[PostgresConnection]:
        """Run this owner's reads on a connection already scoped to its schema."""
        active = dict(_CURRENT_CONNECTIONS.get() or {})
        active[self.transaction_key] = connection
        token = _CURRENT_CONNECTIONS.set(active)
        try:
            yield connection
        finally:
            _CURRENT_CONNECTIONS.reset(token)

    @contextmanager
    def read_current(self) -> Iterator[PostgresConnection]:
        """Use the current transaction or a write-capable autocommit session."""
        with self._connection(autocommit=True) as connection:
            yield connection

    @contextmanager
    def connect(self) -> Iterator[PostgresConnection]:
        """Open a transactional connection for stores that own commit boundaries."""

        with self._connection() as connection:
            restore_autocommit = connection.raw.autocommit and not connection.in_transaction
            if restore_autocommit:
                connection.raw.autocommit = False
            try:
                yield connection
                if connection.in_transaction:
                    connection.commit()
            except BaseException:
                if connection.in_transaction:
                    connection.rollback()
                raise
            finally:
                if restore_autocommit and not connection.raw.closed:
                    connection.raw.autocommit = True

    @contextmanager
    def read(self) -> Iterator[PostgresConnection]:
        """Inherit a transaction, otherwise use server-side read-only autocommit."""
        with self._connection(autocommit=True, read_only=True) as connection:
            yield connection

    @contextmanager
    def read_transaction(self) -> Iterator[PostgresConnection]:
        current = self._current_connection()
        if current is not None and current.in_transaction:
            yield current
            return
        with self._connection(read_only=True) as connection, _read_only_transaction(connection.raw):
            yield connection

    @contextmanager
    def readonly_snapshot(self) -> Iterator[PostgresConnection]:
        """Read installed state in an independent, repeatable read-only transaction.

        Preview callers must not inherit a writer's uncommitted state or invoke
        schema installation on a cold process.
        """
        # Keep the independent admission slot even when this domain's only
        # slot is held by a writer. Reuse the regular session configuration.
        owner = _raw_owner(os.getpid(), self.dsn, configuration().society_read_worker, None, None)
        with owner._checkout(
            schema=self.schema, row_factory=_portal_row_factory, domain_settings=True, autocommit=True, read_only=True,
        ) as raw, _read_only_transaction(raw, repeatable=True):
            exists = raw.execute(
                "SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname=%s",
                (self.schema,),
            ).fetchone()
            if exists is None:
                raise RuntimeError(f"PostgreSQL schema {self.schema!r} is not installed")
            yield PostgresConnection(raw)

    @contextmanager
    def snapshot(self) -> Iterator[PostgresConnection]:
        """A read-only transaction whose statements all see one committed snapshot."""

        current = self._current_connection()
        if current is not None and current.in_transaction:
            yield current
            return
        with self._connection(read_only=True) as connection, _read_only_transaction(connection.raw, repeatable=True):
            yield connection

    @contextmanager
    def transaction(self) -> Iterator[PostgresConnection]:
        current = self._current_connection()
        if current is not None and current.in_transaction:
            yield current
            return
        with _owned_transaction([self.transaction_key], self._connection()) as connection:
            yield connection

    def after_commit(self, callback: Callable[[], Any], *, connection=None) -> None:
        key = self.transaction_key
        if connection is not None:
            # A domain can write qualified tables in another owner's transaction.
            # Match the provided physical session, even across schema wrappers.
            target = getattr(connection, "raw", connection)
            for owner, candidate in (_CURRENT_CONNECTIONS.get() or {}).items():
                if candidate.raw is target:
                    key = owner
                    break
        callbacks = _AFTER_COMMIT.get().get(key)
        if callbacks is None:
            if self._current_connection() is not None and self._current_connection().in_transaction:
                raise RuntimeError("Post-commit effects require an owned write transaction")
            callback()
        else:
            callbacks.append(callback)

    def write(self, operation: Callable[[PostgresConnection], T]) -> T:
        psycopg, _dict_row, _pool = _postgres_modules()
        deadline = time.monotonic() + 30.0
        delay = 0.005
        while True:
            try:
                with self.transaction() as connection:
                    return operation(connection)
            except (
                psycopg.errors.DeadlockDetected,
                psycopg.errors.LockNotAvailable,
                psycopg.errors.SerializationFailure,
            ):
                # The owner of an existing transaction must retry the whole
                # operation, not a fragment on its now-aborted connection.
                if self._current_connection() is not None:
                    raise
                if time.monotonic() >= deadline:
                    raise
                time.sleep(delay)
                delay = next_delay(delay, 0.1)

    def try_task_lock(self, key: int):
        """Exclusive nonblocking ownership. No transaction or session is exposed."""
        with self._pool_lock:
            sessions = self._advisory_sessions
        return sessions.try_task_lock(key, f"tfi:{self._instance}:advisory:{os.getpid()}"[:63])

    @contextmanager
    def advisory_lock(self, key: int, *, blocking: bool = True, shared: bool = False,
                      timeout: float | None = None, yield_session: bool = False):
        """Hold a session lock across transactions. Timed waits yield false on expiry.

        Callers fencing external effects can retain the session to check ownership.
        Never return a session to the idle cache after exposing it to a caller.
        """
        deadline = time.monotonic() + timeout if timeout is not None else None
        suffix = '_shared' if shared else ''
        with self._pool_lock:
            sessions = self._advisory_sessions
        with sessions.connection(f"tfi:{self._instance}:advisory:{os.getpid()}"[:63]) as connection:
            if deadline is not None:
                timeout = deadline - time.monotonic()
            if timeout is not None and timeout <= 0:
                yield None if yield_session else False
                return
            if blocking:
                import psycopg
                try:
                    with connection.transaction():
                        if timeout is not None:
                            connection.execute("SELECT set_config('lock_timeout', %s, true), "
                                               "set_config('statement_timeout','0',true)",
                                               (str(max(1, int(timeout * 1000))),))
                        connection.execute(f"SELECT pg_advisory_lock{suffix}(%s)", (key,))
                    held = True
                except psycopg.errors.LockNotAvailable:
                    if timeout is None:
                        raise
                    held = False
            else:
                held = bool(connection.execute(f"SELECT pg_try_advisory_lock{suffix}(%s)", (key,)).fetchone()[0])
            try:
                if yield_session:
                    yield connection if held else None
                else:
                    yield held
            finally:
                if held and not connection.closed:
                    try:
                        unlocked = connection.execute(f"SELECT pg_advisory_unlock{suffix}(%s)", (key,)).fetchone()[0]
                        if not unlocked:
                            connection.close()
                    except Exception as exc:
                        # Closing the session releases its advisory lock as well.
                        logging.getLogger(__name__).debug("Advisory unlock of %s failed (%s); closing its session",
                                                          key, type(exc).__name__)
                        connection.close()
                if yield_session:
                    connection.close()

    def close(self) -> None:
        with self._pool_lock:
            self._advisory_sessions.close()
            self._advisory_sessions = AdvisorySessions(self.dsn)
            super().close()


@lru_cache(maxsize=8)
def _raw_owner(pid, dsn, read_worker, scope, max_size):
    return _PoolOwner(dsn, ("independent", scope), max_size=max_size)


@contextmanager
def pooled_connection(dsn, *, schema=None, row_factory=None, autocommit=False, timeout=None, max_size=None):
    """Independent checkout with DSN defaults, even inside a domain transaction."""
    from psycopg.rows import tuple_row

    owner = _raw_owner(os.getpid(), dsn, configuration().society_read_worker, schema, max_size)
    with owner._checkout(schema=schema, row_factory=row_factory or tuple_row, autocommit=autocommit,
                         domain_settings=False, timeout=timeout) as raw:
        yield raw
