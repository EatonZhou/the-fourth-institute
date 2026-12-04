"""Durable filesystem effects; object owners keep registration authority.

Enqueue with the owner's transaction. Reservations survive crashes and block
reuse until cleanup commits. The initiating service executes its own durable tasks.
"""
from __future__ import annotations

from contextlib import nullcontext
from functools import lru_cache
from hashlib import sha256
from uuid import uuid4

from .paths import DirectoryComparison, cleanup_location, cleanup_path, lexical_path, remove_path
from ..portal.database import _database_schema, portal_database, portal_database_url
from ..database.time import decode_times
from ..runtime_configuration import configuration
from ..tasks import store as tasks
from ..tasks.kinds import declaration


_COMPONENTS = ('resource', 'web', 'execution', 'society')
KINDS = tuple('directory-cleanup.' + component for component in _COMPONENTS)
_KIND_SQL = ','.join(repr(kind) for kind in KINDS)


def current_kind():
    component = configuration().component
    if component == 'dev-web':
        component = 'web'
    # Offline maintenance acts on the directory owner's behalf.
    return 'directory-cleanup.' + (component if component in _COMPONENTS else 'resource')


class _RegistrationPathLocks:
    def __init__(self, connection, paths):
        self.connection = connection
        self.paths = paths

    def require(self, connection, path):
        if connection is not self.connection or lexical_path(path) not in self.paths:
            raise ValueError('Path outside locked registration')


class DirectoryPendingCleanup(FileExistsError):
    def __init__(self, cleanup_id: str):
        self.cleanup_id = cleanup_id
        super().__init__('Directory is reserved for pending cleanup: ' + cleanup_id)


def initialize_directory_schema(connection, schema):
    connection.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
                       (f'"{schema}".cleanup:init',))
    if connection.execute('SELECT to_regclass(%s)', (f'"{schema}".cleanup',)).fetchone()[0]:
        raise RuntimeError('Directory cleanup tasks require the offline maintenance window')
    connection.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
    initialize_reservations_schema(connection, schema)


def install_cleanup_indexes(connection):
    table = f'"{_database_schema("business_tasks")}".tasks'
    connection.execute(f"""CREATE UNIQUE INDEX IF NOT EXISTS directory_cleanup_operation_path
        ON {table} ((payload->>'operation_id'), (payload->>'location'))
        WHERE kind IN ({_KIND_SQL})""")


def install_cleanup_guard(connection):
    """Terminal tasks release directory claims even on generic cancellation.

    A filesystem walk may outlive its task lease. Its advisory lock prevents
    cancellation from exposing the path until the walk and its receipt finish.
    """
    directory = f'"{_database_schema("directory_lifecycle")}"'
    table = f'"{_database_schema("business_tasks")}".tasks'
    connection.execute(f"""CREATE OR REPLACE FUNCTION {directory}.finish_cleanup_task()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE worker text := 'cleanup-worker:' || NEW.task_id;
        BEGIN
          IF current_setting('tfi.directory_finishing_task',true) IS DISTINCT FROM NEW.task_id
             AND NOT pg_try_advisory_xact_lock(('x' || substr(encode(sha256(
                 convert_to('{directory}.cleanup:worker:' || NEW.task_id,'UTF8')),'hex'),1,16))::bit(64)::bigint)
          THEN RETURN NULL; END IF;
          DELETE FROM {directory}.path_reservations WHERE operation_id=worker;
          IF to_regclass('{directory}.directory_dependencies') IS NOT NULL THEN
              DELETE FROM {directory}.directory_dependencies
              WHERE (kind='cleanup' AND object_id=NEW.task_id) OR (kind='reservation' AND object_id=worker);
          END IF;
          RETURN NEW;
        END $$""")
    connection.execute(f"""CREATE OR REPLACE TRIGGER directory_cleanup_terminal BEFORE UPDATE OF state ON {table}
        FOR EACH ROW WHEN (NEW.kind IN ({_KIND_SQL}) AND OLD.state IS DISTINCT FROM NEW.state
        AND NEW.state IN ('cancelled','succeeded','failed'))
        EXECUTE FUNCTION {directory}.finish_cleanup_task()""")


def initialize_reservations_schema(connection, schema):
    connection.execute(f'''CREATE TABLE IF NOT EXISTS "{schema}".path_reservations (
        operation_id TEXT NOT NULL,
        location TEXT NOT NULL,
        purpose TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY(operation_id,location)
    )''')


def install_directory_storage():
    """Install directory owners before ResourceService accepts work.

    Only current structures and guards are installed. Dependency rows, dirty
    evidence and readiness belong to the explicit full-owner bootstrap and
    are never rebuilt or certified by ordinary service startup.
    """
    from . import dependencies as deps
    from .move_store import initialize_move_schema
    from .retention import RetentionStore
    from ..owned_path_deletion import OwnedPathDeletionStore
    from ..resource.lifecycle import LifecycleStore

    queue = DirectoryCleanupStore()
    with queue.database.install_schema() as connection:
        initialize_directory_schema(connection, queue.database.schema)
        install_cleanup_indexes(connection)
        initialize_move_schema(connection, queue.database.schema)
        deps.initialize(connection)
        install_cleanup_guard(connection)
        deps.install_claim_guard(connection, table=queue.reservations, kind='reservation', key='operation_id')
    RetentionStore().install()
    LifecycleStore().install()
    OwnedPathDeletionStore().install()


class DirectoryCleanupStore:
    def __init__(self):
        self.database = portal_database(schema='directory_lifecycle')
        self.lock_namespace = f'"{self.database.schema}".cleanup'
        self.tasks = f'"{_database_schema("business_tasks")}".tasks'
        # A relational projection lets existing directory observations keep
        # their semantics and lets PostgreSQL push subject and state predicates down.
        self.rows = f"""(SELECT task_id AS cleanup_id,subject AS owner_id,actor,
            payload->>'operation_id' AS operation_id,payload->>'location' AS location,
            payload->'preserved_locations' AS preserved_locations,created_at,next_attempt_at AS available_at,
            CASE WHEN state='succeeded' THEN ended_at END AS completed_at,
            attempts,last_error,state,kind FROM {self.tasks} WHERE kind IN ({_KIND_SQL})) AS cleanup"""
        self.reservations = f'"{self.database.schema}".path_reservations'

    def install(self):
        """Explicit owner startup; commit schema and queue tables together."""
        tasks.install()
        with self.database.install_schema() as connection:
            initialize_directory_schema(connection, self.database.schema)
            install_cleanup_indexes(connection)
            if self.database.schema == _database_schema('directory_lifecycle'):
                install_cleanup_guard(connection)

    def inspect_restore(self, *, owner_id, path, limit=256):
        """Bounded point-in-time observation, without initialization or reservations.

        A full overlap scan is needed because stored locations use the owner's
        path comparison rules. An incomplete scan never establishes clearance.
        """
        if not owner_id or type(limit) is not int or not 1 <= limit <= 256:
            raise ValueError('Cleanup inspection requires an owner and bounded limit')
        target = lexical_path(path)
        with self.database.snapshot() as connection:
            missing = [name for name, table in (('cleanup', self.tasks), ('reservations', self.reservations))
                       if connection.execute('SELECT to_regclass(%s)', (table,)).fetchone()[0] is None]
            if missing:
                return {'status': 'indeterminate', 'reason': 'table_not_found', 'missing': missing,
                        'clear': False, 'truncated': False}
            own = connection.execute(f'SELECT cleanup_id,completed_at,state FROM {self.rows} '
                'WHERE owner_id=%s ORDER BY created_at,cleanup_id LIMIT %s', (owner_id, limit + 1)).fetchall()
            pending = connection.execute(f'SELECT location FROM {self.rows} '
                "WHERE state IN ('queued','running','expiring') ORDER BY created_at,cleanup_id LIMIT %s", (limit + 1,)).fetchall()
            reservations = connection.execute(f'SELECT location FROM {self.reservations} '
                'ORDER BY operation_id,location LIMIT %s', (limit + 1,)).fetchall()
        truncated = any(len(rows) > limit for rows in (own, pending, reservations))
        comparison = DirectoryComparison()
        overlaps = [sum(comparison.overlaps(target, cleanup_path(row['location']))
                        for row in rows[:limit]) for rows in (pending, reservations)]
        terminal = bool(own) and len(own) <= limit and all(row['completed_at'] for row in own)
        return {'status': 'indeterminate' if truncated else 'observed', 'truncated': truncated,
                'cleanup_terminal': terminal, 'cleanup_found': bool(own),
                'cleanup': [{'cleanup_id': row['cleanup_id'],
                             'status': ('completed' if row['completed_at'] else row['state']
                                        if row['state'] in ('failed','cancelled') else 'pending')} for row in own[:limit]],
                'overlapping_pending': overlaps[0], 'overlapping_reservations': overlaps[1],
                'clear': not truncated and not any(overlaps), 'limit': limit}

    def verify_manuscript_cleanup(self, *, owner_id, original_path, connection):
        """Verify this manuscript, not a cache sharing the same owner ID.

        Called under the existing path lock in the restoration transaction.
        Missing tables or an incomplete bounded observation fail closed.
        """
        if connection.execute('SELECT to_regclass(%s)', (self.tasks,)).fetchone()[0] is None:
            raise ValueError('Manuscript cleanup storage is missing')
        rows = connection.execute(f'SELECT cleanup_id,location,completed_at FROM {self.rows} '
            'WHERE owner_id=%s ORDER BY cleanup_id LIMIT 257', (owner_id,)).fetchall()
        if len(rows) > 256:
            raise ValueError('Manuscript cleanup observation is indeterminate')
        compare = DirectoryComparison()
        target = lexical_path(original_path)
        matches = [row for row in rows if compare.contains(target, cleanup_path(row['location']))
                   and compare.contains(cleanup_path(row['location']), target)]
        if not matches or any(not row['completed_at'] for row in matches):
            raise ValueError('Original manuscript cleanup is not proven terminal')
        return [{'cleanup_id': row['cleanup_id'], 'location': row['location'],
                 'completed_at': row['completed_at'].isoformat()} for row in matches]

    def lock(self, connection):
        # Serialize short path decisions, never the physical filesystem walk.
        # Durable reservations protect overlapping paths between transactions.
        connection.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
                           (self.lock_namespace + ':paths',))

    def lock_registration_paths(self, connection, paths):
        """Known locations share the legacy gate. Ancestors conflict with descendants.

        Take all keys in one order before registry locks; never extend the set.
        Native comparison rejects different case-folded components up front.
        """
        paths = frozenset(lexical_path(path) for path in paths)
        if not paths:
            raise ValueError('Directory registration needs a location')
        connection.execute('SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))',
                           (self.lock_namespace + ':paths',))
        keys = {}
        for path in paths:
            for parent in path.parents:
                keys.setdefault(parent.as_posix().casefold(), False)
            keys[path.as_posix().casefold()] = True
        for key, exclusive in sorted(keys.items()):
            function = 'pg_advisory_xact_lock' if exclusive else 'pg_advisory_xact_lock_shared'
            connection.execute(f'SELECT {function}(hashtextextended(%s,0))',
                               (self.lock_namespace + ':registration-location:' + key,))
        return _RegistrationPathLocks(connection, paths)

    def pending_at(self, path, *, connection=None, include_descendants=True):
        target = lexical_path(path)
        with nullcontext(connection) if connection is not None else self.database.read() as conn:
            from . import dependencies as deps
            if deps.available(conn):
                candidates = deps.overlaps(conn, target, comparison=DirectoryComparison(), kinds=['cleanup'])
                rows = conn.execute(f'SELECT cleanup_id,location FROM {self.rows} '
                    "WHERE state IN ('queued','running','expiring') AND cleanup_id=ANY(%s::text[])",
                    ([row['object_id'] for row in candidates],)).fetchall()
            else:
                rows = conn.execute(f'SELECT cleanup_id,location FROM {self.rows} '
                                    "WHERE state IN ('queued','running','expiring') ORDER BY created_at,cleanup_id").fetchall()
        comparison = DirectoryComparison()
        return [row['cleanup_id'] for row in rows
                if (comparison.overlaps(target, cleanup_path(row['location'])) if include_descendants
                    else comparison.contains(cleanup_path(row['location']), target))]

    def assert_available(self, path, *, connection, operation_id=None, registration_paths=None):
        self._assert_available(path, connection=connection, operation_id=operation_id,
                               registration_paths=registration_paths)

    def assert_execution_available(self, path, *, connection):
        """Reserve execution locations inside the affected directory.

        A parent binding grants access; it does not make every child directory
        the current execution location. Registration mutations still check
        overlap in both directions, including ancestor replacement.
        """
        self._assert_available(path, connection=connection, for_execution=True)

    def _assert_available(self, path, *, connection, operation_id=None, for_execution=False, registration_paths=None):
        if registration_paths is None:
            self.lock(connection)
        else:
            registration_paths.require(connection, path)
        pending = self.pending_at(path, connection=connection, include_descendants=not for_execution)
        if pending:
            raise DirectoryPendingCleanup(pending[0])
        target = lexical_path(path)
        rows = self.reservations_at(path, connection=connection)
        comparison = DirectoryComparison()
        for row in rows:
            reserved = cleanup_path(row['location'])
            conflict = (comparison.contains(reserved, target)
                        if for_execution
                        else comparison.overlaps(target, reserved))
            if row['operation_id'] != operation_id and conflict:
                raise FileExistsError('Directory is reserved by operation: ' + row['operation_id'])

    def reserve(self, path, *, operation_id, purpose, connection):
        from .dependencies import prepare_write
        prepare_write(connection)
        if not operation_id or not purpose:
            raise ValueError('Directory reservation requires operation identity and purpose')
        self.assert_available(path, connection=connection, operation_id=operation_id)
        created = bool(connection.execute(f'INSERT INTO {self.reservations}(operation_id,location,purpose) VALUES (%s,%s,%s) '
                                       'ON CONFLICT(operation_id,location) DO NOTHING',
                                       (operation_id, cleanup_location(path), purpose)).rowcount)
        self.refresh_reservations(operation_id, connection=connection)
        return created

    def reservations_at(self, path, *, connection):
        from . import dependencies as deps
        if not deps.available(connection):
            return connection.execute(f'SELECT * FROM {self.reservations}').fetchall()
        candidates = deps.overlaps(connection, lexical_path(path), comparison=DirectoryComparison(), kinds=['reservation'])
        operations = sorted({row['object_id'] for row in candidates})
        return connection.execute(f'SELECT * FROM {self.reservations} WHERE operation_id=ANY(%s::text[])', (operations,)).fetchall()

    def refresh_reservations(self, operation_id, *, connection):
        from . import dependencies as deps
        if deps.installed(connection):
            rows = connection.execute(f'SELECT location FROM {self.reservations} WHERE operation_id=%s', (operation_id,)).fetchall()
            deps.replace(connection, 'reservation', operation_id, [
                (row['location'], operation_id, cleanup_path(row['location']), 'claim') for row in rows])

    def refresh_cleanup(self, cleanup_id, *, connection):
        from . import dependencies as deps
        if deps.installed(connection):
            row = connection.execute(f'SELECT owner_id,location,state FROM {self.rows} WHERE cleanup_id=%s', (cleanup_id,)).fetchone()
            entries = [] if not row or row['state'] not in ('queued','running','expiring') else [('', row['owner_id'], cleanup_path(row['location']), 'claim')]
            deps.replace(connection, 'cleanup', cleanup_id, entries)

    def release(self, operation_id, *, connection):
        self.lock(connection)
        connection.execute(f'DELETE FROM {self.reservations} WHERE operation_id=%s', (operation_id,))
        self.refresh_reservations(operation_id, connection=connection)

    def enqueue(self, path, *, owner_id, operation_id, actor, connection, preserved_locations=None, allocation_identity=None):
        from .dependencies import prepare_write
        prepare_write(connection)
        if not owner_id or not operation_id:
            raise ValueError('Directory cleanup requires owner and operation identity')
        self.lock(connection)
        location = cleanup_location(path)
        row = connection.execute(f'SELECT * FROM {self.rows} WHERE operation_id=%s AND location=%s',
                                 (operation_id, location)).fetchone()
        if row:
            if allocation_identity and row['state'] in ('queued','running','expiring'):
                previous = tasks.read_task(connection, row['kind'], row['cleanup_id'])['payload']
                if previous.get('allocation_identity') != allocation_identity:
                    raise ValueError('Cleanup allocation identity changed')
            if row['owner_id'] != owner_id or row['actor'] != actor:
                raise ValueError('Cleanup operation identity already belongs to another request')
            if preserved_locations is not None and row['preserved_locations'] != preserved_locations:
                raise ValueError('Cleanup preservation manifest changed')
            return row['cleanup_id']
        cleanup_id = 'cleanup_' + uuid4().hex
        payload = {'operation_id': operation_id, 'location': location,
                   'preserved_locations': preserved_locations or []}
        if allocation_identity is not None:
            payload['allocation_identity'] = allocation_identity
        tasks.enqueue(connection, kind=current_kind(), task_id=cleanup_id, subject=owner_id, actor=actor,
                      payload=payload)
        self.refresh_cleanup(cleanup_id, connection=connection)
        return cleanup_id

    def update_paths(self, connection, row, location, preserved):
        import json
        connection.execute(f"""UPDATE {self.tasks} SET payload=payload || %s::jsonb,updated_at=now()
            WHERE kind IN ({_KIND_SQL}) AND task_id=%s AND state IN ('queued','running','expiring')""",
            (json.dumps({'location': location, 'preserved_locations': preserved}), row['cleanup_id']))
        self.refresh_cleanup(row['cleanup_id'], connection=connection)

    def status(self, *, owner_id=None, cleanup_id=None, connection=None, unfinished=False):
        unfinished_filter = "state IN ('queued','running','expiring') AND" if unfinished else ''
        with nullcontext(connection) if connection is not None else self.database.read() as conn:
            rows = conn.execute(f'SELECT * FROM {self.rows} WHERE {unfinished_filter} '
                                '(%s::text IS NULL OR owner_id=%s) AND (%s::text IS NULL OR cleanup_id=%s) '
                                'ORDER BY created_at,cleanup_id',
                                (owner_id, owner_id, cleanup_id, cleanup_id)).fetchall()
        return [{**decode_times(row, ('created_at', 'available_at', 'completed_at')),
                 'status': ('completed' if row['state'] == 'succeeded' else row['state']
                            if row['state'] in ('failed','cancelled') else 'retry' if row['last_error'] else 'pending')}
                for row in rows]

    def worker_lease_key(self, cleanup_id):
        """Shared identity for physical cleanup and coordinated migration."""
        return int.from_bytes(sha256((self.lock_namespace + ':worker:' + cleanup_id).encode()).digest()[:8],
                              'big', signed=True)

    def _worker_lease(self, cleanup_id):
        return self.database.advisory_lock(self.worker_lease_key(cleanup_id), blocking=False)

    def execute(self, job, *, identity=None, allocation=None):
        """Keep path exclusion through the filesystem effect and its durable acknowledgement."""
        from .paths import deletion_roots
        from ..owned_path_deletion import OwnedPathDeletionStore
        from .dependencies import prepare_write

        cleanup_id = job['task_id']
        with self._worker_lease(cleanup_id) as held:
            if not held:
                return 1
            with self.database.transaction() as connection:
                self.lock(connection)
                prepare_write(connection)
                row = connection.execute(f"""SELECT * FROM {self.tasks} WHERE kind=%s AND task_id=%s
                      AND state='running' AND lease_owner=%s AND attempts=%s
                      AND lease_until>clock_timestamp() FOR UPDATE""",
                      (job['kind'], cleanup_id, job['lease_owner'], job['attempts'])).fetchone()
                if not row:
                    return None
                if row['cancel_requested_at']:
                    connection.execute("SELECT set_config('tfi.directory_finishing_task',%s,true)", (cleanup_id,))
                    tasks.finish(connection, job, state='cancelled')
                    self.release('cleanup-worker:' + cleanup_id, connection=connection)
                    self.refresh_cleanup(cleanup_id, connection=connection)
                    return None
                payload = row['payload']
                path = cleanup_path(payload['location'])
                operation = allocation or ('cleanup-worker:' + cleanup_id)
                reserved = self.reservations_at(path, connection=connection)
                compare = DirectoryComparison()
                if any(r['operation_id'] != operation and compare.overlaps(path, cleanup_path(r['location']))
                       for r in reserved):
                    return 1
                own = [r for r in reserved if r['operation_id'] == operation]
                if allocation:
                    if (allocation != payload['operation_id'] or identity != payload.get('allocation_identity') or not identity or
                            not any(r['location'] == payload['location'] for r in own)):
                        raise ValueError('Allocation cleanup reservation is missing')
                else:
                    if own and (len(own) != 1 or own[0]['location'] != payload['location']
                                or own[0]['purpose'] != 'directory-cleanup'):
                        raise ValueError('Cleanup worker reservation identity changed')
                    connection.execute(f'INSERT INTO {self.reservations}(operation_id,location,purpose) '
                                       'VALUES (%s,%s,%s) ON CONFLICT DO NOTHING',
                                       (operation, payload['location'], 'directory-cleanup'))
                    self.refresh_reservations(operation, connection=connection)

            error = ''
            try:
                if allocation:
                    OwnedPathDeletionStore().remove(path, identity)
                else:
                    cuts = [cleanup_path(p) for p in payload['preserved_locations']]
                    for root in deletion_roots(path, cuts) if cuts else [path]:
                        remove_path(root)
            except (OSError, ValueError) as exc:
                error = str(exc)[:4000] or type(exc).__name__
            with self.database.transaction() as connection:
                self.lock(connection)
                # Physical reservations are committed before the walk. On
                # restart, only a new authenticated task lease can adopt them.
                with_error = min(3600, 30 * 2**min(job['attempts'] - 1, 7))
                connection.execute("SELECT set_config('tfi.directory_finishing_task',%s,true)", (cleanup_id,))
                tasks.finish(connection, job, error=error, delay=with_error if error else None)
                self.refresh_cleanup(cleanup_id, connection=connection)
                if not error or not allocation:
                    self.release(operation, connection=connection)
        return None

    def advance_owner(self, owner_id):
        with self.database.read() as conn:
            rows = conn.execute(f"""SELECT cleanup_id FROM {self.rows} WHERE owner_id=%s AND kind=%s
                AND state='queued' AND available_at<=now() ORDER BY available_at,cleanup_id""",
                (owner_id, current_kind())).fetchall()
        return [self.advance(row['cleanup_id']) for row in rows]

    def advance(self, cleanup_id, *, allocation=None, identity=None):
        """Attempt a just-admitted task in this owner, with the scanner's lease protocol."""
        row, = self.status(cleanup_id=cleanup_id)
        kind = row['kind']
        if kind == current_kind():
            with tasks.database().transaction() as conn:
                job = tasks.claim_one(conn, uuid4().hex, kind, cleanup_id,
                                      owner_service=declaration(kind).owner_service, lease_seconds=30)
            if job:
                if allocation:
                    delay = self.execute(job, allocation=allocation, identity=identity)
                else:
                    from ..tasks.attempts import attempt_scope
                    with attempt_scope(job):
                        delay = run_cleanup(cleanup_id, job['payload'])
                if delay:
                    with tasks.database().transaction() as conn:
                        tasks.finish(conn, job, delay=delay, error='Waiting for overlapping directory reservation')
        return self.status(cleanup_id=cleanup_id)[0]

    def run_reserved(self, *, cleanup_id, operation_id, identity):
        return self.advance(cleanup_id, allocation=operation_id, identity=identity)


def run_cleanup(task_id, payload):
    job = tasks.current_attempt()
    if not job or job['task_id'] != task_id:
        raise ValueError('Directory cleanup requires a current task lease')
    queue = get_directory_cleanup_store()
    identity = payload.get('allocation_identity')
    if identity is None:
        return queue.execute(job)
    # Recover the allocator's native and session locks before using its
    # frozen identity to remove an allocation after a process exit.
    from ..lifetime_execution_lease import execution_lease
    operation = payload['operation_id']
    namespace = queue.database.schema
    key = int.from_bytes(sha256((namespace + ':' + operation).encode()).digest()[:8], 'big', signed=True)
    with queue.database.advisory_lock(key, blocking=False) as acquired:
        if not acquired:
            return 1
        with execution_lease(operation, namespace=namespace, blocking=False) as ended:
            if not ended:
                return 1
            return queue.execute(job, allocation=operation, identity=identity)


def expire_cleanup(task_id, payload, reason):
    store = get_directory_cleanup_store()
    # A live filesystem walk holds this lock even if its task lease
    # expired. Never release its path or declare a terminal during the walk.
    with store._worker_lease(task_id) as held:
        if not held:
            raise RuntimeError('Directory cleanup in progress')
        with store.database.transaction() as connection:
            store.lock(connection)
            job = tasks.current_attempt()
            if not job or job['task_id'] != task_id:
                raise ValueError('Directory expiry requires a current task lease')
            connection.execute("SELECT set_config('tfi.directory_finishing_task',%s,true)", (task_id,))
            if tasks.finish(connection, job, error=reason):
                store.release('cleanup-worker:' + task_id, connection=connection)
                store.refresh_cleanup(task_id, connection=connection)


@lru_cache(maxsize=16)
def _store(dsn, schema):
    return DirectoryCleanupStore()


def get_directory_cleanup_store():
    return _store(portal_database_url(), _database_schema('directory_lifecycle'))
