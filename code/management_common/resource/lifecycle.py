"""Durable ownership of newly allocated resources by a bounded operation.

This association grants no permissions. Callers still use each resource's
normal deletion entry. Existing IDs (reads, updates and retries) are not owned.
"""
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
import hashlib
import time

from management_common.portal.database import portal_database
from management_common.postgres.database import row_values
from management_common.lifetime_execution_lease import execution_lease

_CURRENT = ContextVar("resource_lifecycle", default="")


def current_lifecycle():
    return _CURRENT.get()


class LifecycleStore:
    def __init__(self):
        self.db = portal_database(schema="resource_lifecycle")

    def install(self):
        """Explicit owner startup; schema and lifecycle tables commit together."""
        def initialize(db):
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended('resource_lifecycle:init',0))")
            db.execute("CREATE TABLE IF NOT EXISTS scopes (id TEXT PRIMARY KEY, actor TEXT NOT NULL, "
                       "run_id TEXT NOT NULL, case_id TEXT NOT NULL, state TEXT NOT NULL, "
                       "assigned_residents TEXT[] NOT NULL DEFAULT '{}')")
            db.execute("CREATE INDEX IF NOT EXISTS scopes_assigned_residents ON scopes USING gin(assigned_residents) "
                       "WHERE state<>'complete'")
            db.execute("CREATE TABLE IF NOT EXISTS allocations (ordinal BIGSERIAL PRIMARY KEY, "
                       "resource_id TEXT UNIQUE NOT NULL, scope_id TEXT NOT NULL REFERENCES scopes(id), released BOOLEAN NOT NULL DEFAULT FALSE)")
        with self.db.install_schema() as db:
            initialize(db)

    def open(self, key, *, actor, run_id, case_id):
        scope_id = hashlib.sha256(key.encode()).hexdigest()
        self.db.write(lambda db: db.execute(
            "INSERT INTO scopes(id,actor,run_id,case_id,state) VALUES (%s,%s,%s,%s,'open') ON CONFLICT DO NOTHING",
            (scope_id, actor, run_id, case_id)))
        with self.db.read() as db:
            row = db.execute("SELECT * FROM scopes WHERE id=%s", (scope_id,)).fetchone()
        if (row['actor'], row['run_id'], row['case_id'], row['state']) != (actor, run_id, case_id, 'open'):
            raise ValueError("Resource lifecycle is already closed or belongs to another operation")
        return scope_id

    def bind(self, scope_id, actor):
        def write(db):
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (actor,))
            previous = db.execute("SELECT id,state FROM scopes WHERE assigned_residents @> ARRAY[%s] AND state<>'complete'", (actor,)).fetchone()
            if previous and previous['id'] != scope_id and previous['state'] != 'complete':
                raise ValueError("Resident still belongs to an unfinished resource lifecycle")
            row = db.execute("SELECT state FROM scopes WHERE id=%s FOR UPDATE", (scope_id,)).fetchone()
            if not row or row['state'] != 'open':
                raise ValueError("Resource lifecycle is not open")
            db.execute("UPDATE scopes SET assigned_residents=array_append(assigned_residents,%s) "
                       "WHERE id=%s AND NOT (%s=ANY(assigned_residents))", (actor, scope_id, actor))
        self.db.write(write)

    def for_actor(self, actor):
        with self.db.read() as db:
            row = db.execute("SELECT id FROM scopes WHERE assigned_residents @> ARRAY[%s] AND state<>'complete'", (actor,)).fetchone()
        return row[0] if row else ''

    def scope(self, scope_id):
        with self.db.read() as db:
            row = db.execute('SELECT * FROM scopes WHERE id=%s', (scope_id,)).fetchone()
        return dict(row) if row else None

    def assert_open(self, scope_id, *, connection):
        """Fence an owner's commit against request_close in the same transaction."""
        if not scope_id:
            return
        row = connection.execute(f'SELECT state FROM "{self.db.schema}".scopes WHERE id=%s FOR SHARE',
                                 (scope_id,)).fetchone()
        if not row or row['state'] != 'open':
            raise ValueError('Resource lifecycle is closed')

    @contextmanager
    def _execution_lease(self, scope_id, *, shared, blocking=True):
        """One admission/quiescence mechanism for scopes, owners and sealing."""
        with self.db.advisory_lock(self.lock_key(scope_id), shared=shared,
                                   blocking=blocking) as acquired:
            if not acquired:
                yield False
                return
            with execution_lease(scope_id, namespace=self.db.schema,
                                 shared=shared, blocking=blocking) as running:
                yield running

    @contextmanager
    def owner_lease(self, scope_id):
        """Keep pre-registration effects visible to seal, including nested calls."""
        if not scope_id:
            yield
            return
        with self._execution_lease(scope_id, shared=True):
            with self.db.transaction() as connection:
                self.assert_open(scope_id, connection=connection)
            yield

    def for_run(self, run_id):
        with self.db.read() as db:
            return [dict(row) for row in db.execute('SELECT * FROM scopes WHERE run_id=%s AND state<>%s',
                                                   (run_id, 'complete')).fetchall()]

    def request_close(self, scope_id):
        """Reject new requests while existing holders finish or are terminated."""
        self.db.write(lambda db: db.execute("UPDATE scopes SET state='closing' WHERE id=%s AND state='open'", (scope_id,)))

    def closing_runs(self):
        with self.db.read() as db:
            return [row[0] for row in db.execute("SELECT DISTINCT run_id FROM scopes WHERE state='closing'").fetchall()]

    def lock_key(self, scope_id):
        with self.db.read() as db:
            return db.execute("SELECT hashtextextended(%s,0)", (scope_id,)).fetchone()[0]

    def seal(self, scope_id, *, timeout=90):
        # Never queue an exclusive lock behind a request: it may still need a
        # nested RPC's shared lock to finish. Wait without blocking that RPC.
        deadline = time.monotonic() + timeout
        while True:
            with self._execution_lease(scope_id, shared=False, blocking=False) as acquired:
                if acquired:
                    self.db.write(lambda db: db.execute(
                        "UPDATE scopes SET state='closing' WHERE id=%s AND state='open'", (scope_id,)))
                    return
            if time.monotonic() >= deadline:
                raise TimeoutError('Resource lifecycle still has active requests')
            time.sleep(0.05)

    def pending(self, scope_id):
        with self.db.read() as db:
            return [row[0] for row in db.execute("SELECT resource_id FROM allocations WHERE scope_id=%s AND NOT released ORDER BY ordinal DESC", (scope_id,)).fetchall()]

    def owns(self, scope_id, resource_id):
        """Allocation provenance survives deletion and successful cleanup."""
        with self.db.read() as db:
            return db.execute("SELECT 1 FROM allocations WHERE scope_id=%s AND resource_id=%s",
                              (scope_id, resource_id)).fetchone() is not None

    def prepare_name_reuse(self, resource_id, *, connection, allow_current=True):
        """Detach an allocation only after its scope has completed.

        The resource owner holds the name/directory exclusion and proves the
        old instance deleted. An open request in the same scope keeps ownership
        of its replacement. Another scope must have finished all cleanup.
        """
        table = f'"{self.db.schema}".allocations'
        row = connection.execute(f'''SELECT a.ordinal, a.scope_id, a.released, s.state
            FROM {table} a JOIN "{self.db.schema}".scopes s ON s.id=a.scope_id
            WHERE a.resource_id=%s FOR UPDATE OF a FOR SHARE OF s''', (resource_id,)).fetchone()
        if row is None:
            return
        ordinal, scope_id, released, state = row_values(row)
        if allow_current and scope_id == current_lifecycle() and state == 'open':
            connection.execute(f'UPDATE {table} SET released=FALSE WHERE ordinal=%s', (ordinal,))
            return
        if not released or state != 'complete':
            if not allow_current:
                raise ValueError('Previous project allocation scope is still open')
            raise RuntimeError('Previous Project resource lifecycle cleanup is pending')
        connection.execute(f'DELETE FROM {table} WHERE ordinal=%s', (ordinal,))

    def actors(self, scope_id):
        """Residents assigned to this operation, including its new identities."""
        with self.db.read() as db:
            return {row[0] for row in db.execute(
                "SELECT unnest(assigned_residents) FROM scopes WHERE id=%s UNION "
                "SELECT resource_id FROM allocations WHERE scope_id=%s AND resource_id LIKE 'resident_%%'",
                (scope_id, scope_id)).fetchall()}

    def released(self, scope_id, resource_id):
        self.db.write(lambda db: db.execute("UPDATE allocations SET released=TRUE WHERE scope_id=%s AND resource_id=%s", (scope_id, resource_id)))

    def complete(self, scope_id):
        def write(db):
            if db.execute("SELECT 1 FROM allocations WHERE scope_id=%s AND NOT released LIMIT 1", (scope_id,)).fetchone():
                raise RuntimeError("Resource lifecycle still has unreleased resources")
            db.execute("UPDATE scopes SET state='complete',assigned_residents='{}' WHERE id=%s AND state='closing'", (scope_id,))
        self.db.write(write)


@contextmanager
def lifecycle_scope(scope_id='', *, actor='', read_only=False):
    inherited = current_lifecycle()
    if inherited and scope_id and scope_id != inherited:
        raise ValueError("Cannot switch resource lifecycle within a request")
    scope_id = scope_id or inherited
    if not scope_id:
        yield
        return
    store = LifecycleStore()
    # Readers validate the committed scope. A writer, including an inherited
    # background operation, needs its own holder until its effects finish.
    with nullcontext() if read_only else store.owner_lease(scope_id):
        with store.db.read() as db:
            row = db.execute("SELECT actor,state,assigned_residents FROM scopes WHERE id=%s", (scope_id,)).fetchone()
        if not row or row['state'] != 'open':
            raise ValueError("Resource lifecycle is closed")
        if not inherited and actor != row['actor'] and actor not in row['assigned_residents']:
            raise PermissionError("Resource lifecycle does not belong to this caller")
        token = _CURRENT.set(scope_id)
        try:
            yield
        finally:
            _CURRENT.reset(token)


def record_allocation(resource_id, *, owner_id='', connection=None, scope_id=None, require_owner=False):
    if scope_id is None:
        scope_id = current_lifecycle()
        if resource_id.partition('_')[0] == 'notice':
            return
    # Additional Workspaces survive unbinding and need explicit deletion.
    # Notices are durable operational history, not disposable test fixtures.
    if not scope_id:
        return
    store = LifecycleStore()
    if owner_id and not store.owns(scope_id, owner_id):
        return  # A lazy identity for an existing owner's root is a dependency.
    def insert(conn):
        table = f'"{store.db.schema}".allocations'
        result = conn.execute(f'INSERT INTO {table}(resource_id,scope_id) VALUES (%s,%s) ON CONFLICT DO NOTHING',
                              (resource_id, scope_id))
        if require_owner and not result.rowcount:
            row = conn.execute(f'SELECT scope_id FROM {table} WHERE resource_id=%s', (resource_id,)).fetchone()
            if row is None or row_values(row)[0] != scope_id:
                raise ValueError("Registration allocation belongs to a different scope")
    if connection is None:
        store.db.write(insert)
    else:
        insert(connection)
