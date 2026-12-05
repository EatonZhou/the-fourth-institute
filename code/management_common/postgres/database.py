from __future__ import annotations
from management_common.runtime_configuration import configuration

import os
import logging
import re
import threading
import time
import weakref
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from functools import partial
from typing import Any, TypeVar
from urllib.parse import urlsplit, urlunsplit

from management_common.backoff import next_delay
from .commit_observation import transaction_exit
from .advisory_sessions import AdvisorySessions, clear_idle_sessions


T = TypeVar("T")
_AFTER_COMMIT: ContextVar[dict] = ContextVar("database_after_commit", default={})


_IDENTIFIER = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


class _SharedPool:
    __slots__ = ("pool", "references")

    def __init__(self, pool: Any) -> None:
        self.pool = pool
        self.references = 1


# Starting psycopg workers may run a database owner's weakref finalizer on
# the new thread. Finalizers must be able to acquire the registry meanwhile.
_POOL_CREATION_LOCK = threading.Lock()
_POOL_REGISTRY_LOCK = threading.RLock()
_POOL_REGISTRY: dict[tuple[int, str, str, int, int, float, bool], _SharedPool] = {}


def pool_diagnostics() -> dict:
    """Numeric ownership/capacity counters; never expose DSNs or parameters."""
    with _POOL_REGISTRY_LOCK:
        records = [(key[2] or 'shared', shared.references, shared.pool)
                   for key, shared in _POOL_REGISTRY.items() if key[0] == os.getpid()]
    pools = []
    for schema, references, pool in records:
        stats = pool.get_stats()
        pools.append({'schema': schema, 'owners': references,
                      'closed': bool(pool.closed),
                      'stats': {key: value for key, value in stats.items() if type(value) is int}})
    return {'pool_count': len(pools), 'pools': pools}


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

    def __init__(self, columns: tuple[str, ...], values: Sequence[object]) -> None:
        self._columns = columns
        self._index = {name: offset for offset, name in enumerate(columns)}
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


def row_mapping(cursor, row):
    if row is None:
        return None
    if isinstance(row, tuple):
        return dict(zip((column.name for column in cursor.description), row))
    return dict(row)


def _portal_row_factory(cursor: Any):
    if cursor.description is None:
        return lambda values: PostgresRow((), values)
    columns = tuple(column.name for column in cursor.description)

    def make_row(values: Sequence[object]) -> PostgresRow:
        return PostgresRow(columns, values)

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
        from psycopg_pool import ConnectionPool
    except ImportError as exc:  # pragma: no cover - exercised by deployment checks
        raise RuntimeError(
            "PostgreSQL Lineage storage requires psycopg[binary,pool]"
        ) from exc
    return psycopg, _portal_row_factory, ConnectionPool


@contextmanager
def _commit_on_exit(raw):
    yield
    raw.commit()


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
        return self.raw.execute(
            statement,
            tuple(parameters or ()),
            prepare=prepare,
        )

    def executemany(
        self,
        statement: str,
        parameters: Sequence[Sequence[object]],
    ) -> None:
        # psycopg exposes executemany() on Cursor, not Connection.  Portal
        # stores use this only for batched mutations and do not consume a
        # result cursor.
        with self.raw.cursor() as cursor:
            cursor.executemany(
                statement,
                parameters,
            )

    def executescript(self, script: str) -> None:
        # PostgreSQL accepts a multi-statement simple query when no parameters
        # are present.
        self.raw.execute(script, prepare=False)

    def commit(self) -> None:
        with transaction_exit(self.raw, _commit_on_exit(self.raw)):
            pass

    def rollback(self) -> None:
        self.raw.rollback()

    def close(self) -> None:
        # Pool ownership stays with PostgresDatabase; a logical connection does
        # not own the shared process pool.
        return None


_CURRENT_CONNECTIONS: ContextVar[
    dict[tuple[str, str, str], PostgresConnection] | None
] = ContextVar("postgres_current_connections", default=None)


class _SchemaConnection(PostgresConnection):
    """Schema-bound statements on a connection shared by an atomic transaction."""

    def __init__(self, raw: Any, schema: str) -> None:
        super().__init__(raw)
        self.schema = schema

    def _activate(self) -> None:
        self.raw.execute("SELECT set_config('search_path', %s, true)", (self.schema,))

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
    with databases[0]._connection_pool().connection() as raw:
        with transaction_exit(raw, raw.transaction()):
            active.update({key: _SchemaConnection(raw, key[1]) for key in keys})
            token = _CURRENT_CONNECTIONS.set(active)
            try:
                yield
            finally:
                _CURRENT_CONNECTIONS.reset(token)


def _release_pool(key, pool):
    if key[0] != os.getpid():
        return
    with _POOL_REGISTRY_LOCK:
        shared = _POOL_REGISTRY.get(key)
        if shared is None or shared.pool is not pool:
            return
        shared.references -= 1
        if shared.references:
            return
        del _POOL_REGISTRY[key]
    pool.close()


def _bind_session_schema(schema: str, connection: Any) -> None:
    psycopg, _, _ = _postgres_modules()
    connection.execute(
        psycopg.sql.SQL("SET search_path TO {}").format(
            psycopg.sql.Identifier(schema)
        )
    )
    connection.commit()
    connection._portal_session_schema = schema


def _configure_session(schema: str, connection: Any) -> None:
    _, row_factory, _pool = _postgres_modules()
    connection.row_factory = row_factory
    connection.execute("SET timezone = 'UTC'")
    connection.execute("SET lock_timeout = '30s'")
    connection.execute("SET statement_timeout = '360s'")
    connection.execute("SET jit = off")
    _bind_session_schema(schema, connection)


def has_enlisted_connection(*schemas):
    """Composite readers must not publish state derived from a caller's transaction."""
    active = _CURRENT_CONNECTIONS.get() or {}
    return any(key[1] in schemas for key in active) if schemas else bool(active)


class PostgresDatabase:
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
        read_worker = configuration().society_read_worker
        # Read workers share one bounded pool across domains. A borrowed
        # physical session is bound to one owner for the whole checkout.
        self._shared_schemas = read_worker
        configured_max = int(
            configuration().postgres_pool_size
        )
        # Each process opens one pool per schema. Idle pools release their
        # connections after max_idle so the site stays under max_connections;
        # busy pools keep reusing theirs within that window.
        selected_min = 0 if min_size is None else min_size
        selected_max = configured_max if max_size is None else max_size
        # Projection processes execute one read at a time. Apply their limit
        # after the domain factory's explicit size, which otherwise bypasses it.
        if read_worker:
            selected_min = min(selected_min, 1)
            selected_max = 2
        self._min_size = max(0, int(selected_min))
        self._max_size = max(1, self._min_size, int(selected_max))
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
        self._application_name = (
            f"tfi:{instance}:{'read' if read_worker else self.schema}:{os.getpid()}"
        )[:63]
        self._pool_lock = threading.Lock()
        self._pool: Any = None
        self._pool_pid = 0
        self._pool_finalizer = None
        self._advisory_sessions = AdvisorySessions(self.dsn)
        self._lock_application_name = f"tfi:{instance}:advisory:{os.getpid()}"[:63]
        self._snapshot_application_name = f"tfi:{instance}:snapshot:{os.getpid()}"[:63]
        self._configure = partial(_configure_session, self.schema)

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

    def _connection_pool(self) -> Any:
        process_id = os.getpid()
        with self._pool_lock:
            if self._pool is not None:
                if self._pool_pid == process_id and not self._pool.closed:
                    return self._pool
                self._pool_finalizer()
                self._pool = None
            key = (
                process_id,
                self.dsn,
                "" if self._shared_schemas else self.schema,
                self._min_size,
                self._max_size,
                self._max_idle,
                self._shared_schemas,
            )
            with _POOL_CREATION_LOCK:
                with _POOL_REGISTRY_LOCK:
                    shared = _POOL_REGISTRY.get(key)
                    if shared is not None:
                        shared.references += 1
                if shared is None:
                    _psycopg, row_factory, ConnectionPool = _postgres_modules()
                    pool = ConnectionPool(
                        conninfo=self.dsn,
                        min_size=self._min_size,
                        max_size=self._max_size,
                        max_idle=self._max_idle,
                        timeout=90.0,
                        reconnect_timeout=900.0,
                        kwargs={
                            "row_factory": row_factory,
                            "application_name": self._application_name,
                        },
                        configure=self._configure,
                        open=True,
                        name=f"portal-{self.schema}-{process_id}",
                    )
                    try:
                        pool.wait(timeout=45.0)
                    except BaseException:
                        # A failed acquisition must not leave an unregistered
                        # pool's workers and connections alive.
                        pool.close()
                        raise
                    shared = _SharedPool(pool)
                    with _POOL_REGISTRY_LOCK:
                        _POOL_REGISTRY[key] = shared
            self._pool = shared.pool
            self._pool_pid = process_id
            self._pool_finalizer = weakref.finalize(self, _release_pool, key, shared.pool)
            self._pool_finalizer.atexit = False
            return self._pool

    @contextmanager
    def _connection(self, *, autocommit: bool = False) -> Iterator[PostgresConnection]:
        current = self._current_connection()
        if current is not None:
            yield current
            return
        pool = self._connection_pool()
        with ExitStack() as checkout:
            raw = checkout.enter_context(pool.connection())
            # Pool sessions are idle at checkout. Nested reads keep the active
            # owner's transaction and its visibility of uncommitted writes.
            if raw.autocommit != autocommit:
                raw.autocommit = autocommit
            with transaction_exit(raw, checkout.pop_all()):
                yield from self._borrowed_connection(raw)

    def _borrowed_connection(self, raw) -> Iterator[PostgresConnection]:
        if self._shared_schemas and raw._portal_session_schema != self.schema:
            # Complete the switch before starting the caller's transaction.
            # A rollback or an explicit commit by that caller must not
            # change the owner of the next statement on this checkout.
            _bind_session_schema(self.schema, raw)
        connection = PostgresConnection(raw)
        active = dict(_CURRENT_CONNECTIONS.get() or {})
        active[self.transaction_key] = connection
        token = _CURRENT_CONNECTIONS.set(active)
        try:
            yield connection
        finally:
            _CURRENT_CONNECTIONS.reset(token)

    @contextmanager
    def read_current(self) -> Iterator[PostgresConnection]:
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
        with self._connection(autocommit=True) as connection:
            yield connection

    @contextmanager
    def read_transaction(self) -> Iterator[PostgresConnection]:
        current = self._current_connection()
        if current is not None and current.in_transaction:
            yield current
            return
        with self._connection() as connection:
            with transaction_exit(connection.raw, connection.raw.transaction()):
                yield connection

    @contextmanager
    def readonly_snapshot(self) -> Iterator[PostgresConnection]:
        """Read installed state in an independent, repeatable read-only transaction.

        Preview callers must not inherit a writer's uncommitted state or invoke
        schema installation on a cold process. This connection deliberately
        bypasses the pool and the current-transaction context.
        """
        psycopg, row_factory, _pool = _postgres_modules()
        with psycopg.connect(
            self.dsn, autocommit=True, row_factory=row_factory,
            application_name=self._snapshot_application_name,
        ) as raw:
            with raw.transaction():
                raw.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                raw.execute("SET LOCAL timezone = 'UTC'")
                raw.execute("SET LOCAL lock_timeout = '30s'")
                raw.execute("SET LOCAL statement_timeout = '360s'")
                raw.execute("SET LOCAL jit = off")
                exists = raw.execute(
                    "SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname=%s",
                    (self.schema,),
                ).fetchone()
                if exists is None:
                    raise RuntimeError(f"PostgreSQL schema {self.schema!r} is not installed")
                raw.execute(
                    psycopg.sql.SQL("SET LOCAL search_path TO {}").format(
                        psycopg.sql.Identifier(self.schema)
                    )
                )
                yield PostgresConnection(raw)

    @contextmanager
    def snapshot(self) -> Iterator[PostgresConnection]:
        """A read-only transaction whose statements all see one committed snapshot."""

        current = self._current_connection()
        if current is not None and current.in_transaction:
            yield current
            return
        with self._connection() as connection:
            with connection.raw.transaction():
                connection.raw.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                yield connection

    @contextmanager
    def transaction(self) -> Iterator[PostgresConnection]:
        current = self._current_connection()
        if current is not None and current.in_transaction:
            yield current
            return
        callbacks: list[Callable[[], Any]] = []
        key = self.transaction_key
        token = _AFTER_COMMIT.set({**_AFTER_COMMIT.get(), key: callbacks})
        try:
            with self._connection() as connection:
                with transaction_exit(connection.raw, connection.raw.transaction()):
                    yield connection
        finally:
            _AFTER_COMMIT.reset(token)
        for callback in callbacks:
            try:
                callback()
            except Exception:
                logging.getLogger(__name__).exception("Post-commit notification failed")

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
        with sessions.connection(self._lock_application_name) as connection:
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
                    except Exception:
                        connection.close()
                if yield_session:
                    connection.close()

    def close(self) -> None:
        with self._pool_lock:
            self._advisory_sessions.close()
            self._advisory_sessions = AdvisorySessions(self.dsn)
            if self._pool_finalizer is not None:
                self._pool_finalizer()
                self._pool_finalizer = None
            self._pool = None
