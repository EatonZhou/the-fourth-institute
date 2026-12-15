"""Ownership and retention of generated files without a separate domain object.

Domain objects keep their own path truth. This store owns only feature artifacts;
on expiry it unregisters them and passes a deletion snapshot to the shared queue.
No scheduler or worker is started here.
"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from datetime import timedelta
from hashlib import sha256
from uuid import uuid4

from management_common.clock import utc_now
from .cleanup_store import get_directory_cleanup_store
from .paths import FIXED_ARTIFACT_SCOPES, DirectoryComparison, cleanup_location, cleanup_path, lexical_path, stored_location_filter
from ..instance.manifest import current_instance
from ..portal.database import portal_database


# None means a domain event (or capacity), never a wall-clock guess.
POLICIES = {
    'runtime_tmp': {'days': 0, 'clock': 'finished_at'},
    'test_evidence': {'days': 7, 'clock': 'finished_at'},
    'cache': {'days': None, 'clock': 'capacity_lru'},
    'workbench_build': {'days': 7, 'clock': 'replaced_at'},
    'background': {'days': 7, 'clock': 'finished_at'},
    'provider_session': {'days': 30, 'clock': 'finished_at'},
    'unused_upload': {'days': 7, 'clock': 'created_at'},
    'object_data': {'days': None, 'clock': 'object_deleted'},
}

DDL = """
CREATE TABLE IF NOT EXISTS artifacts (
 location TEXT PRIMARY KEY, owner_id TEXT NOT NULL,
 category TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL,
 eligible_at TIMESTAMPTZ, last_access TIMESTAMPTZ NOT NULL,
 bytes BIGINT NOT NULL CHECK(bytes >= 0), cache_group TEXT NOT NULL DEFAULT '',
 test_run_id TEXT NOT NULL DEFAULT ''
);
"""


def refresh_artifact(connection, location, *, registration_paths=None):
    from . import dependencies as deps
    if not deps.installed(connection):
        return
    table = '"' + portal_database(schema='directory_lifecycle').schema + '".artifacts'
    row = connection.execute(f'SELECT owner_id,category FROM {table} WHERE location=%s', (location,)).fetchone()
    entries = [] if row is None else [('', row['owner_id'], cleanup_path(location),
        'owned' if row['category'] in {'runtime_tmp', 'cache', 'object_data'} else 'protected')]
    deps.replace(connection, 'artifact', location, entries, registration_paths=registration_paths)


def enqueue_directory_cleanup(path, *, owner_id, operation_id, actor, connection):
    """Unregister artifacts covered by a deletion intent in its owner transaction.

    Call only for a tree whose files will be removed. The low-level queue
    owns filesystem effects; retention
    owns invalidating declarations, including those made by other owners.
    """
    return RetentionStore().enqueue_cleanup(
        path, owner_id=owner_id, operation_id=operation_id, actor=actor, connection=connection)


def relocate_artifacts(connection, relocate):
    """Enlist current artifact locations in the enclosing directory move.

    The move owner supplies its one location transformation. Retention owns
    the table and preserves deadlines, ownership and test-run provenance.
    No table means no declarations; do not open another initialization
    transaction while the caller holds the shared path lock.
    """
    from .cleanup_store import DirectoryCleanupStore
    from .dependencies import prepare_write
    prepare_write(connection)
    table = f'"{portal_database(schema="directory_lifecycle").schema}".artifacts'
    queue = DirectoryCleanupStore()
    queue.lock(connection)
    if connection.execute('SELECT to_regclass(%s)', (table,)).fetchone()[0] is None:
        return
    rows = connection.execute(f'SELECT location FROM {table} FOR UPDATE').fetchall()
    for row in rows:
        location = relocate(row['location'])
        if location != row['location']:
            queue.assert_available(cleanup_path(location), connection=connection)
            connection.execute(f'UPDATE {table} SET location=%s WHERE location=%s',
                               (location, row['location']))
            refresh_artifact(connection, row['location'])
            refresh_artifact(connection, location)


def automatic_cache_owner(location):
    return 'cache:' + sha256(location.encode()).hexdigest()


def _rebase_fixed_artifact(connection, table, old, target, *, registration_paths):
    from .dependencies import prepare_write
    prepare_write(connection)
    source = connection.execute(f'SELECT * FROM {table} WHERE location=%s FOR UPDATE', (old,)).fetchone()
    if not source:
        return
    owner = source['owner_id']
    if source['category'] == 'cache' and owner == automatic_cache_owner(old):
        owner = automatic_cache_owner(target)
    existing = connection.execute(f'SELECT * FROM {table} WHERE location=%s FOR UPDATE', (target,)).fetchone()
    if existing:
        if (source['category'] != 'cache' or existing['category'] != 'cache'
                or existing['owner_id'] != owner or existing['cache_group'] != source['cache_group']
                or existing['test_run_id'] != source['test_run_id']):
            raise ValueError(f'Conflicting artifact declarations for {target}')
        if source['last_access'] > existing['last_access']:
            connection.execute(f'UPDATE {table} SET last_access=%s,bytes=%s WHERE location=%s',
                               (source['last_access'], source['bytes'], target))
        connection.execute(f'DELETE FROM {table} WHERE location=%s', (old,))
    else:
        connection.execute(f'UPDATE {table} SET location=%s, owner_id=%s WHERE location=%s', (target, owner, old))
    refresh_artifact(connection, target, registration_paths=registration_paths)


def initialize_retention_schema(connection, schema):
    """Install current artifact declarations and their owner write guard."""
    from .retention_layout import install_layout, physical_table
    install_layout(connection, DDL)
    from .dependencies import guard_new_table
    guard_new_table(connection, table=physical_table(connection), kind='artifact', key='location',
                    watched=['location', 'owner_id', 'category'])


class RetentionStore:
    def __init__(self):
        self.database = portal_database(schema='directory_lifecycle')
        self.table = f'"{self.database.schema}".artifacts'
        self.queue = get_directory_cleanup_store()

    def install(self):
        """Explicit startup, without rewriting legacy declarations or columns."""
        with self.database.install_schema() as connection:
            initialize_retention_schema(connection, self.database.schema)

    @contextmanager
    def locked_path(self, path, *, connection=None, cache_receipt=False):
        """One complete path decision, or join the caller's wider lock order."""
        standalone = connection is None and self.database._current_connection() is None
        with nullcontext(connection) if connection is not None else self.database.transaction() as conn:
            # Composed operations may need additional paths later. Let
            # assert_available take the exclusive gate once in that case.
            locks = self.queue.lock_registration_paths(conn, [path]) if standalone else None
            if not cache_receipt:
                self.queue.assert_available(path, connection=conn, registration_paths=locks)
            elif locks is None:
                # A cache receipt only updates an existing row. Removal
                # during use leaves no row and must not fail the caller.
                self.queue.lock(conn)
            yield conn, locks

    def _lock_deadline_owner(self, connection, owner_id, *, declaring):
        # A finish must see prior declarations, including inserts that
        # have no row to lock yet. Independent declarations may coexist.
        function = 'pg_advisory_xact_lock_shared' if declaring else 'pg_advisory_xact_lock'
        connection.execute(f'SELECT {function}(hashtextextended(%s,0))',
                           (f'{self.table}:deadline:{owner_id}',))

    def declare(self, path, *, category, owner_id, created_at=None,
                finished_at=None, bytes=0, cache_group='', connection=None):
        if category not in POLICIES or not owner_id:
            raise ValueError('File category and directory owner are required')
        created_at = created_at or utc_now()
        clock = POLICIES[category]['clock']
        start = created_at if clock == 'created_at' else finished_at if clock == 'finished_at' else None
        expiry = start + timedelta(days=POLICIES[category]['days']) if start is not None else None
        location = cleanup_location(path)
        from ..resource.lifecycle import current_lifecycle, LifecycleStore
        scope_id = current_lifecycle()
        scope = LifecycleStore().scope(scope_id) if scope_id else None
        test_run_id = scope['run_id'] if scope else ''
        with self.locked_path(path, connection=connection) as (conn, locks):
            if locks is not None and clock == 'finished_at':
                self._lock_deadline_owner(conn, owner_id, declaring=True)
            from .dependencies import prepare_write
            prepare_write(conn)
            if location.partition(':')[0] in FIXED_ARTIFACT_SCOPES:
                _rebase_fixed_artifact(conn, self.table, lexical_path(path).as_posix(), location,
                                       registration_paths=locks)
            prior = conn.execute(f'SELECT owner_id,category FROM {self.table} WHERE location=%s', (location,)).fetchone()
            if prior:
                if (prior['owner_id'], prior['category']) != (owner_id, category):
                    raise ValueError('Artifact already belongs to another owner or category')
                return  # Retries never extend an existing retention deadline.
            conn.execute(f'''INSERT INTO {self.table}
                         (location,owner_id,category,created_at,eligible_at,last_access,bytes,cache_group,test_run_id)
                         VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
                         (location, owner_id, category, created_at, expiry, created_at, bytes, cache_group, test_run_id))
            refresh_artifact(conn, location, registration_paths=locks)

    def finish(self, owner_id, *, at=None, connection=None):
        """The writer confirms work has ended; live Provider sessions never age out."""
        at = at or utc_now()
        deadlines = {category: at + timedelta(days=policy['days'])
                     for category, policy in POLICIES.items() if policy['clock'] == 'finished_at'}
        standalone = connection is None and self.database._current_connection() is None
        with nullcontext(connection) if connection is not None else self.database.transaction() as conn:
            if standalone:
                self.queue.lock(conn, shared=True)
                self._lock_deadline_owner(conn, owner_id, declaring=False)
            else:
                self.queue.lock(conn)
            conn.execute(f'UPDATE {self.table} AS artifact SET eligible_at=policy.deadline '
                         'FROM unnest(%s::text[], %s::timestamptz[]) AS policy(category,deadline) '
                         'WHERE artifact.owner_id=%s AND artifact.category=policy.category '
                         'AND artifact.eligible_at IS NULL',
                         (list(deadlines), list(deadlines.values()), owner_id))

    def used(self, path, *, owner_id, connection=None):
        """An accepted upload becomes object data, owned by its consuming object."""
        if not owner_id:
            raise ValueError('Consumed upload requires its object owner')
        with nullcontext(connection) if connection is not None else self.database.transaction() as conn:
            from .dependencies import prepare_write
            prepare_write(conn)
            self.queue.assert_available(path, connection=conn)
            registered = conn.execute(f'SELECT category FROM {self.table} WHERE location=%s FOR UPDATE',
                                      (cleanup_location(path),)).fetchone()
            if registered is None:
                raise ValueError('Upload retention registration is missing; complete the offline migration first')
            if registered['category'] not in {'unused_upload', 'object_data'}:
                raise ValueError('Only an original upload can be consumed')
            conn.execute(f"UPDATE {self.table} SET owner_id=%s,category='object_data',eligible_at=NULL WHERE location=%s AND category='unused_upload'",
                         (owner_id, cleanup_location(path)))
            refresh_artifact(conn, cleanup_location(path))

    def touch(self, path, *, bytes=None, at=None):
        with self.locked_path(path) as (conn, _):
            conn.execute(f'UPDATE {self.table} SET last_access=%s,bytes=coalesce(%s,bytes) WHERE location=%s',
                         (at or utc_now(), bytes, cleanup_location(path)))

    def unregister_tree(self, roots, *, connection):
        """Forget all declarations covered by removed roots, without new effects.

        Nested owners do not protect contents of a deleted outer tree.
        Path membership uses the same boundary rules as directory deletion;
        filesystem absence is not evidence that a declaration has expired.
        """
        self.queue.lock(connection)
        roots = tuple(lexical_path(root) for root in roots)
        if not roots:
            return 0
        # Take fresh mapping/case evidence only within this locked decision.
        # Do not lock or repeatedly parse unrelated registrations on deletion.
        instance = current_instance()
        comparison = DirectoryComparison()
        predicate, params = stored_location_filter(roots, instance, comparison)
        rows = connection.execute(
            f'SELECT location FROM {self.table} WHERE {predicate} FOR UPDATE', params).fetchall()
        locations = []
        for row in rows:
            path = cleanup_path(row['location'], instance=instance)
            if any(comparison.contains(root, path) for root in roots):
                locations.append(row['location'])
        if not locations:
            return 0
        return connection.execute(f'DELETE FROM {self.table} WHERE location=ANY(%s::text[])',
                                  (locations,)).rowcount

    def enqueue_cleanup(self, path, *, owner_id, operation_id, actor, connection, allocation_identity=None):
        cleanup_id = self.queue.enqueue(path, owner_id=owner_id, operation_id=operation_id,
                                        actor=actor, connection=connection, allocation_identity=allocation_identity)
        # A completed operation may be retried after the location was reused.
        # Its receipt must not invalidate declarations from the new lifetime.
        if self.queue.status(cleanup_id=cleanup_id, connection=connection)[0]['status'] != 'completed':
            self.unregister_tree([path], connection=connection)
        return cleanup_id

    def _release(self, row, connection):
        # An earlier outer release in this batch may already cover this row.
        # Do not re-enqueue a stale snapshot or count it as another release.
        if not connection.execute(f'DELETE FROM {self.table} WHERE location=%s',
                                  (row['location'],)).rowcount:
            return None
        return self.enqueue_cleanup(
            cleanup_path(row['location']), owner_id=row['owner_id'],
            operation_id='retention:' + uuid4().hex, actor='directory-retention', connection=connection,
        )

    def forget_upload_registration(self, location, *, connection):
        """Detach an original upload without scheduling filesystem deletion."""
        from .dependencies import prepare_write
        prepare_write(connection)
        connection.execute(f"DELETE FROM {self.table} WHERE location=%s AND category IN ('object_data','unused_upload')",
                           (location,))
        refresh_artifact(connection, location)

    def _detach_chat_uploads(self, rows, connection):
        from ..upload.chat_metadata import legacy_chat_registration
        keep = []
        for row in rows:
            if legacy_chat_registration(row):
                self.forget_upload_registration(row['location'], connection=connection)
            else:
                keep.append(row)
        return keep

    def release_owner(self, owner_id, *, connection=None, preserved_paths=()):
        with nullcontext(connection) if connection is not None else self.database.transaction() as conn:
            self.queue.lock(conn)
            rows = conn.execute(f'SELECT * FROM {self.table} WHERE owner_id=%s FOR UPDATE', (owner_id,)).fetchall()
            rows = self._detach_chat_uploads(rows, conn)
            if preserved_paths:
                from .paths import deletion_roots
                released = 0
                for row in rows:
                    roots = deletion_roots(cleanup_path(row['location']), preserved_paths)
                    if not conn.execute(f'DELETE FROM {self.table} WHERE location=%s',
                                        (row['location'],)).rowcount:
                        continue
                    for root in roots:
                        self.enqueue_cleanup(root, owner_id=owner_id,
                            operation_id='retention:' + uuid4().hex,
                            actor='directory-retention', connection=conn)
                    released += 1
                return released
            return sum(self._release(row, conn) is not None for row in rows)

    def release_run(self, run_id):
        """Queue the run's generated artifacts for removal and return their cleanup IDs.

        Evidence keeps seven days. Shared caches keep their capacity policy;
        shared builds use authoritative references after application deletion.
        """
        if not run_id:
            raise ValueError('Test run ID required')
        with self.database.transaction() as connection:
            self.queue.lock(connection)
            rows = connection.execute(f'''SELECT * FROM {self.table} WHERE test_run_id=%s
                AND category NOT IN ('test_evidence','workbench_build','cache') FOR UPDATE''', (run_id,)).fetchall()
            cleanup_ids = []
            for row in rows:
                cleanup_id = self._release(row, connection)
                if cleanup_id is not None:
                    cleanup_ids.append(cleanup_id)
            return cleanup_ids

    def release_path(self, path, *, connection=None):
        with nullcontext(connection) if connection is not None else self.database.transaction() as conn:
            self.queue.lock(conn)
            row = conn.execute(f'SELECT * FROM {self.table} WHERE location=%s FOR UPDATE',
                               (cleanup_location(path),)).fetchone()
            if row:
                self._release(row, conn)
            return bool(row)

    def registered_children(self, root, *, categories):
        """Return declarations immediately under one root, without walking files."""
        prefix = cleanup_location(root)
        if not prefix.endswith(':'):
            prefix = prefix.rstrip('/') + '/'
        with self.database.read() as connection:
            rows = connection.execute(f'''SELECT location FROM {self.table}
                WHERE starts_with(location,%s) AND length(location)>%s
                AND position('/' in substring(location from %s))=0
                AND category=ANY(%s::text[]) ORDER BY location''',
                (prefix, len(prefix), len(prefix)+1, list(categories))).fetchall()
        return [cleanup_path(row['location']) for row in rows]

    def _sweep_candidate(self, connection, candidate):
        # The scan is advisory. Never claim a touched, replaced or relocated
        # row, even if a new lifetime reused the same location and owner ID.
        return connection.execute(f'SELECT * FROM {self.table} '
                                  'WHERE location=%s AND xmin::text=%s FOR UPDATE',
                                  (candidate['location'], candidate['revision'])).fetchone()

    def _sweep_cache(self, group, capacity):
        from ..cache_retention_lock import cache_lease

        with self.database.read() as conn:
            rows = conn.execute(f"SELECT location,bytes,xmin::text AS revision FROM {self.table} "
                                "WHERE category='cache' AND cache_group=%s ORDER BY last_access,location",
                                (group,)).fetchall()
        size = sum(row['bytes'] for row in rows)
        count = 0
        for candidate in rows:
            if size <= capacity:
                break
            # Acquire the external lease before a connection or directory
            # lock. Keep it through the commit that publishes the cleanup.
            with cache_lease(cleanup_path(candidate['location']), blocking=False) as acquired:
                if not acquired:
                    continue
                with self.database.transaction() as conn:
                    self.queue.lock(conn)
                    # An outer release may have evicted other members of the
                    # same group since the scan. Never rely on the old total.
                    size = conn.execute(f"SELECT coalesce(sum(bytes),0) FROM {self.table} "
                                        "WHERE category='cache' AND cache_group=%s",
                                        (group,)).fetchone()[0]
                    if size <= capacity:
                        break
                    row = self._sweep_candidate(conn, candidate)
                    if row and self._release(row, conn) is not None:
                        size -= row['bytes']
                        count += 1
        return count

    def sweep(self, *, now=None, cache_capacities=None, owner_id=None, categories=None):
        """Discover without the path gate. Retire and enqueue one lifetime atomically."""
        now = now or utc_now()
        capacities = cache_capacities or {}
        if any(capacity < 0 for capacity in capacities.values()):
            raise ValueError('Cache capacity cannot be negative')
        with self.database.read() as conn:
            rows = conn.execute(f'SELECT location,xmin::text AS revision FROM {self.table} WHERE eligible_at<=%s '
                                'AND (%s::text IS NULL OR owner_id=%s) '
                                'AND (%s::text[] IS NULL OR category=ANY(%s::text[])) ORDER BY location',
                                (now, owner_id, owner_id, categories, categories)).fetchall()
        count = 0
        for candidate in rows:
            with self.database.transaction() as conn:
                self.queue.lock(conn)
                row = self._sweep_candidate(conn, candidate)
                if row and self._detach_chat_uploads([row], conn):
                    count += self._release(row, conn) is not None
        for group, capacity in capacities.items():
            count += self._sweep_cache(group, capacity)
        return {'queued': count}
