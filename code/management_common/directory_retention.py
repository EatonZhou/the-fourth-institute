"""Ownership and retention of generated files without a separate domain object.

Domain objects keep their own path truth. This store owns only feature artifacts;
on expiry it unregisters them and passes a deletion snapshot to the shared queue.
No scheduler or worker is started here.
"""
from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import os
from uuid import uuid4

from .directory_cleanup_store import get_directory_cleanup_store
from .directory_paths import (FIXED_ARTIFACT_SCOPES, DirectoryComparison, cleanup_location,
                              cleanup_path, contains, lexical_path)
from .instance_manifest import AREAS, current_instance
from .portal_database import portal_database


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


def utc_now():
    return datetime.now(timezone.utc)


def refresh_artifact(connection, location):
    from . import directory_dependencies as deps
    if not deps.installed(connection):
        return
    table = '"' + portal_database(schema='directory_retention').schema + '".artifacts'
    row = connection.execute(f'SELECT owner_id,category FROM {table} WHERE location=%s', (location,)).fetchone()
    entries = [] if row is None else [('', row['owner_id'], cleanup_path(location),
        'owned' if row['category'] in {'runtime_tmp', 'cache', 'object_data'} else 'protected')]
    deps.replace(connection, 'artifact', location, entries)


def _tree_location_filter(roots, instance, comparison):
    """Conservative stored-location candidates; native membership is final.

    Stored area paths and historical absolute paths can name the same tree.
    Prefixes stop at the first uncertain native case rule. Windows historical
    separator/drive spellings need the full fallback; no SQL case folding is
    used as a substitute for DirectoryComparison's filesystem evidence.
    """
    if os.name == 'nt':
        return 'TRUE', ()
    exact = set()
    for root in roots:
        prefix = comparison.case_sensitive_prefix(root)
        exact.add(prefix.as_posix())
        exact.add(cleanup_location(prefix, instance=instance))
        for area in AREAS:
            area_root = instance.area(area)
            if area_root.is_relative_to(prefix):
                exact.add(area + ':')
            elif prefix.is_relative_to(area_root):
                exact.add(area + ':' + prefix.relative_to(area_root).as_posix())
    exact = sorted(exact)
    children = [value if value.endswith(('/', ':')) else value + '/' for value in exact]
    # Old absolute spellings may normalize dots, separators or '~'. Keep them
    # in the candidate set, together with malformed locations whose existing
    # parser must still reject them. Canonical declarations use the prefixes.
    legacy = r'//|(^|/|:)\.{1,2}(/|$)|/$|^~|:/'
    return (
        '(location=ANY(%s::text[]) OR EXISTS '
        '(SELECT 1 FROM unnest(%s::text[]) AS p(prefix) WHERE starts_with(location,p.prefix)) '
        'OR location ~ %s OR (NOT starts_with(location,\'/\') '
        'AND NOT split_part(location,\':\',1)=ANY(%s::text[])))',
        (exact, children, legacy, list(AREAS)),
    )


def enqueue_directory_cleanup(path, *, owner_id, operation_id, actor, connection):
    """Unregister artifacts covered by a deletion intent in its owner transaction.

    Call only for a tree whose files will be removed. The low-level queue
    owns filesystem effects; retention
    owns invalidating declarations, including those made by other owners.
    """
    return RetentionStore(connection=connection).enqueue_cleanup(
        path, owner_id=owner_id, operation_id=operation_id, actor=actor, connection=connection)


def relocate_artifacts(connection, relocate):
    """Enlist current artifact locations in the enclosing directory move.

    The move owner supplies its one location transformation. Retention owns
    the table and preserves deadlines, ownership and test-run provenance.
    No table means no declarations; do not open another initialization
    transaction while the caller holds the shared path lock.
    """
    from .directory_cleanup_store import DirectoryCleanupStore
    from .directory_dependencies import prepare_write
    prepare_write(connection)
    table = f'"{portal_database(schema="directory_retention").schema}".artifacts'
    queue = DirectoryCleanupStore(connection=connection)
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


def _rebase_fixed_artifact(connection, table, old, target):
    from .directory_dependencies import prepare_write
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
    refresh_artifact(connection, target)


def migrate_fixed_artifacts(*, apply=False):
    """Use the retention owner lock and preserve declarations and retention clocks."""
    store = RetentionStore()
    instance = current_instance()
    roots = [instance.directory(scope).as_posix() for scope in FIXED_ARTIFACT_SCOPES]
    prefixes = [root + '/' for root in roots]
    with store.database.transaction() as connection:
        store.queue.lock(connection)
        rows = connection.execute(f'SELECT location FROM {store.table} WHERE location=ANY(%s::text[]) '
                                  'OR EXISTS (SELECT 1 FROM unnest(%s::text[]) AS p(prefix) '
                                  'WHERE starts_with(location,p.prefix)) ORDER BY location', (roots, prefixes)).fetchall()
        if apply:
            for row in rows:
                old = row['location']
                _rebase_fixed_artifact(connection, store.table, old, cleanup_location(old))
    return len(rows)


class RetentionStore:
    def __init__(self, *, connection=None):
        self.database = portal_database(schema='directory_retention')
        self.table = f'"{self.database.schema}".artifacts'
        if connection is not None:
            from .directory_cleanup_store import DirectoryCleanupStore
            self.queue = DirectoryCleanupStore(connection=connection)
            if self._needs_initialize(connection):
                self._initialize(connection)
            return
        self.queue = get_directory_cleanup_store()
        with self.database.read() as connection:
            needs_initialize = self._needs_initialize(connection)
        if needs_initialize:
            self.database.write(self._initialize)

    def _needs_initialize(self, connection):
        return connection.execute('''SELECT to_regclass(%s) IS NULL OR EXISTS (
            SELECT 1 FROM pg_attribute WHERE attrelid=to_regclass(%s)
            AND attname='origin' AND NOT attisdropped)''', (self.table, self.table)).fetchone()[0]

    def _initialize(self, connection):
        connection.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (self.table,))
        # Recheck after serializing installers. Ordinary store construction
        # reads the catalog only; upgraded instances do not take a DDL lock.
        if connection.execute('SELECT to_regclass(%s)', (self.table,)).fetchone()[0] is None:
            connection.execute(f'CREATE SCHEMA IF NOT EXISTS "{self.database.schema}"')
            connection.executescript(DDL.replace('CREATE TABLE IF NOT EXISTS artifacts',
                                                f'CREATE TABLE IF NOT EXISTS {self.table}'))
            from .directory_dependencies import guard_new_table
            guard_new_table(connection, table=self.table, kind='artifact', key='location',
                            watched=['location', 'owner_id', 'category'])
        if self._needs_initialize(connection):
            # One-time schema upgrade: deadlines and ownership remain intact.
            # The column's CHECK constraint is removed with the column.
            connection.execute(f'ALTER TABLE {self.table} DROP COLUMN origin')

    def declare(self, path, *, category, owner_id, created_at=None,
                finished_at=None, bytes=0, cache_group='', connection=None):
        if category not in POLICIES or not owner_id:
            raise ValueError('File category and directory owner are required')
        created_at = created_at or utc_now()
        clock = POLICIES[category]['clock']
        start = created_at if clock == 'created_at' else finished_at if clock == 'finished_at' else None
        expiry = start + timedelta(days=POLICIES[category]['days']) if start is not None else None
        location = cleanup_location(path)
        from .resource_lifecycle import current_lifecycle, LifecycleStore
        scope_id = current_lifecycle()
        scope = LifecycleStore().scope(scope_id) if scope_id else None
        test_run_id = scope['run_id'] if scope else ''
        with nullcontext(connection) if connection is not None else self.database.transaction() as conn:
            self.queue.assert_available(path, connection=conn)
            from .directory_dependencies import prepare_write
            prepare_write(conn)
            if location.partition(':')[0] in FIXED_ARTIFACT_SCOPES:
                _rebase_fixed_artifact(conn, self.table, lexical_path(path).as_posix(), location)
            prior = conn.execute(f'SELECT owner_id,category FROM {self.table} WHERE location=%s', (location,)).fetchone()
            if prior:
                if (prior['owner_id'], prior['category']) != (owner_id, category):
                    raise ValueError('Artifact already belongs to another owner or category')
                return  # Retries never extend an existing retention deadline.
            conn.execute(f'''INSERT INTO {self.table}
                         (location,owner_id,category,created_at,eligible_at,last_access,bytes,cache_group,test_run_id)
                         VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
                         (location, owner_id, category, created_at, expiry, created_at, bytes, cache_group, test_run_id))
            refresh_artifact(conn, location)

    def finish(self, owner_id, *, at=None, connection=None):
        """The writer confirms work has ended; live Provider sessions never age out."""
        at = at or utc_now()
        with nullcontext(connection) if connection is not None else self.database.transaction() as conn:
            self.queue.lock(conn)
            for category, policy in POLICIES.items():
                if policy['clock'] == 'finished_at':
                    conn.execute(f'UPDATE {self.table} SET eligible_at=%s WHERE owner_id=%s AND category=%s AND eligible_at IS NULL',
                                 (at + timedelta(days=policy['days']), owner_id, category))

    def used(self, path, *, owner_id, connection=None):
        """An accepted upload becomes object data, owned by its consuming object."""
        if not owner_id:
            raise ValueError('Consumed upload requires its object owner')
        with nullcontext(connection) if connection is not None else self.database.transaction() as conn:
            from .directory_dependencies import prepare_write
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
        with self.database.transaction() as conn:
            self.queue.assert_available(path, connection=conn)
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
        predicate, params = _tree_location_filter(roots, instance, comparison)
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

    def enqueue_cleanup(self, path, *, owner_id, operation_id, actor, connection):
        cleanup_id = self.queue.enqueue(path, owner_id=owner_id, operation_id=operation_id,
                                        actor=actor, connection=connection)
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
            return False
        self.enqueue_cleanup(cleanup_path(row['location']), owner_id=row['owner_id'],
                             operation_id='retention:' + uuid4().hex, actor='directory-retention', connection=connection)
        return True

    def release_owner(self, owner_id, *, connection=None, preserved_paths=()):
        with nullcontext(connection) if connection is not None else self.database.transaction() as conn:
            self.queue.lock(conn)
            rows = conn.execute(f'SELECT * FROM {self.table} WHERE owner_id=%s FOR UPDATE', (owner_id,)).fetchall()
            if preserved_paths:
                from .directory_paths import deletion_roots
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
            return sum(self._release(row, conn) for row in rows)

    def release_run(self, run_id):
        """After the run's writers stop, remove its generated fixtures/artifacts.

        Evidence keeps seven days. Shared caches keep their capacity policy;
        shared builds use authoritative references after application deletion.
        """
        if not run_id:
            raise ValueError('Test run ID required')
        with self.database.transaction() as connection:
            self.queue.lock(connection)
            rows = connection.execute(f'''SELECT * FROM {self.table} WHERE test_run_id=%s
                AND category NOT IN ('test_evidence','workbench_build','cache') FOR UPDATE''', (run_id,)).fetchall()
            return sum(self._release(row, connection) for row in rows)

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

    def sweep(self, *, now=None, cache_capacities=None, owner_id=None, categories=None):
        now = now or utc_now()
        count = 0
        with self.database.transaction() as conn:
            self.queue.lock(conn)
            rows = conn.execute(f'SELECT * FROM {self.table} WHERE eligible_at<=%s '
                                'AND (%s::text IS NULL OR owner_id=%s) '
                                'AND (%s::text[] IS NULL OR category=ANY(%s::text[])) FOR UPDATE',
                                (now, owner_id, owner_id, categories, categories)).fetchall()
            for row in rows:
                count += self._release(row, conn)
            for group, capacity in (cache_capacities or {}).items():
                if capacity < 0:
                    raise ValueError('Cache capacity cannot be negative')
                rows = conn.execute(f"SELECT * FROM {self.table} WHERE category='cache' AND cache_group=%s ORDER BY last_access,location FOR UPDATE", (group,)).fetchall()
                size = sum(row['bytes'] for row in rows)
                for row in rows:
                    if size <= capacity:
                        break
                    from .cache_retention_lock import cache_lease
                    with cache_lease(cleanup_path(row['location']), blocking=False) as acquired:
                        if acquired:
                            count += self._release(row, conn)
                            # An evicted outer cache can cover other entries
                            # in this group. Do not evict unrelated survivors
                            # using the batch's now-stale byte total.
                            size = conn.execute(f"SELECT coalesce(sum(bytes),0) FROM {self.table} "
                                                "WHERE category='cache' AND cache_group=%s",
                                                (group,)).fetchone()[0]
        return {'queued': count}
