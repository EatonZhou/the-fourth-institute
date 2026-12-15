"""Directory admission, retention and cleanup order under concurrent transactions.

:module: resource.service
:design: decision_4aa13bc21e8e
"""
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Event, local
from uuid import uuid4

import psycopg
import pytest

from management_common.directory import cleanup_store as cleanup
from management_common.directory.retention import RetentionStore, enqueue_directory_cleanup
from management_common.file.retention import remove_generated
from management_common.postgres.database import PostgresConnection


pytestmark = pytest.mark.empty_execution_registrations


@pytest.fixture(autouse=True)
def installed_cleanup():
    cleanup.DirectoryCleanupStore().install()


def _waits_for_owner(connection, job):
    """Observe the wait edge itself, independent of a request's duration."""
    import time

    deadline = time.monotonic() + 15
    while not job.done():
        row = connection.execute(
            "SELECT locktype,mode FROM pg_locks WHERE NOT granted "
            "AND pg_backend_pid()=ANY(pg_blocking_pids(pid)) LIMIT 1").fetchone()
        if row:
            return (row['locktype'], row['mode'])
        assert time.monotonic() < deadline, "operation neither completed nor waited for owner"
        time.sleep(0.01)
    return None


@pytest.mark.parametrize('operation', ['workspace', 'artifact', 'cache', 'sweep'])
def test_independent_path_work_during_scoped_registration(tmp_path, operation):
    from management_portal.resources.workspace.store import get_workspace_store
    from management_common.file.retention import cache_file

    store = RetentionStore()
    workspace = get_workspace_store()
    target = tmp_path / 'sibling'
    target.mkdir()

    def act():
        if operation == 'workspace':
            return workspace.for_path(str(target), new_id=lambda: 'workspace_100000000000')
        if operation == 'artifact':
            return store.declare(target, category='object_data', owner_id='independent')
        if operation == 'cache':
            with cache_file(target, group='article'):
                (target / 'data').write_bytes(b'abc')
            return
        return store.sweep(cache_capacities={'article': 100})

    with ThreadPoolExecutor(max_workers=1) as pool:
        with store.database.transaction() as connection:
            store.queue.lock_registration_paths(connection, [tmp_path / 'busy'])
            job = pool.submit(act)
            wait = _waits_for_owner(connection, job)
        result = job.result()
    assert wait is None, (operation, wait)
    if operation == 'workspace':
        assert workspace.paths([result])[result] == str(target)
    elif operation == 'sweep':
        assert result == {'queued': 0}
    else:
        with store.database.read() as conn:
            row = conn.execute(f'SELECT category,bytes FROM {store.table} WHERE location=%s',
                               (str(target),)).fetchone()
        assert row['category'] == ('cache' if operation == 'cache' else 'object_data')
        assert row['bytes'] == (3 if operation == 'cache' else 0)


def test_unregister_tree_does_not_lock_unrelated_fixed_artifacts(tmp_path):
    from management_common.instance.manifest import current_instance

    store = RetentionStore()
    instance = current_instance()
    for scope in ('runtime', 'cache'):
        store.declare(instance.directory(scope) / 'busy', category='object_data', owner_id='prior')
    store.declare(tmp_path / 'child', category='object_data', owner_id='target')

    def unregister():
        with store.database.transaction() as conn:
            return store.unregister_tree([tmp_path], connection=conn)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with store.database.transaction() as conn:
            rows = conn.execute(f"SELECT location FROM {store.table} WHERE owner_id='prior' FOR UPDATE").fetchall()
            assert {row['location'] for row in rows} == {'runtime:busy', 'cache:busy'}
            job = pool.submit(unregister)
            wait = _waits_for_owner(conn, job)
        assert job.result() == 1
    assert wait is None, wait


def test_overlap_and_pending_cleanup_still_fence_registration(tmp_path):
    from management_portal.resources.workspace.store import get_workspace_store

    workspace = get_workspace_store()
    target = tmp_path / 'parent' / 'child'
    target.mkdir(parents=True)
    queue = workspace.cleanup
    with ThreadPoolExecutor(max_workers=1) as pool:
        with queue.database.transaction() as conn:
            queue.lock_registration_paths(conn, [target.parent])
            job = pool.submit(workspace.for_path, str(target), new_id=lambda: 'workspace_111111111111')
            wait = _waits_for_owner(conn, job)
        assert job.result() == 'workspace_111111111111'
        assert wait == ('advisory', 'ShareLock')

        with workspace.database.transaction() as conn:
            workspace.mark_deleted('workspace_111111111111', deleted_at='2026-10-10T00:00:00Z',
                                   deleted_by='tester', connection=conn)
            cleanup_id = queue.enqueue(target.parent, owner_id='workspace_111111111111',
                                       operation_id='retire', actor='tester', connection=conn)
            job = pool.submit(workspace.for_path, str(target), new_id=lambda: 'workspace_222222222222')
            # Exact live observations are allowed until commit. Force a
            # real miss for the competing writer under the retiring parent.
            assert job.result(timeout=15) == 'workspace_111111111111'
            sibling = target.parent / 'new'
            sibling.mkdir()
            job = pool.submit(workspace.for_path, str(sibling), new_id=lambda: 'workspace_333333333333')
            wait = _waits_for_owner(conn, job)
        assert wait is not None
        with pytest.raises(cleanup.DirectoryPendingCleanup) as error:
            job.result()
        assert error.value.cleanup_id == cleanup_id
    assert not workspace.rows(['workspace_111111111111', 'workspace_222222222222', 'workspace_333333333333'])


def test_finish_orders_only_its_own_uncommitted_declarations(tmp_path, monkeypatch):
    from datetime import timedelta
    from management_common.clock import utc_now
    from management_common.directory import retention

    store = RetentionStore()
    at = utc_now()
    store.declare(tmp_path / 'other', category='background', owner_id='other')
    refresh = retention.refresh_artifact
    jobs = {}
    waits = {}

    def pause_after_insert(connection, location, **kwargs):
        refresh(connection, location, **kwargs)
        for owner in ('other', 'declaring'):
            jobs[owner] = pool.submit(store.finish, owner, at=at)
            waits[owner] = _waits_for_owner(connection, jobs[owner])

    with ThreadPoolExecutor(max_workers=2) as pool:
        monkeypatch.setattr(retention, 'refresh_artifact', pause_after_insert)
        store.declare(tmp_path / 'new', category='runtime_tmp', owner_id='declaring')
        for job in jobs.values():
            job.result()
    assert waits == {'other': None, 'declaring': ('advisory', 'ExclusiveLock')}
    with store.database.read() as connection:
        rows = connection.execute(f'SELECT owner_id,eligible_at FROM {store.table}').fetchall()
    assert {r['owner_id']: r['eligible_at'] for r in rows} == {
        'other': at + timedelta(days=7), 'declaring': at}


def test_sweep_rechecks_upload_accepted_during_discovery(tmp_path):
    from datetime import timedelta
    from management_common.clock import utc_now

    store = RetentionStore()
    path = tmp_path / 'in-progress'
    store.declare(path, category='unused_upload', owner_id='prior', created_at=utc_now() - timedelta(days=8))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with store.database.transaction() as conn:
            store.used(path, owner_id='accepted', connection=conn)
            job = pool.submit(store.sweep)
            wait = _waits_for_owner(conn, job)
        assert job.result() == {'queued': 0}
    assert wait is not None
    assert not store.queue.pending_at(path)
    with store.database.read() as conn:
        assert conn.execute(f"SELECT owner_id FROM {store.table} WHERE category='object_data' AND location=%s",
                            (str(path),)).fetchone()[0] == 'accepted'


def test_cache_sweep_rechecks_capacity_after_retiring_outer_root(tmp_path):
    from datetime import timedelta
    from management_common.clock import utc_now

    store = RetentionStore()
    root = tmp_path / 'outer'
    survivor = tmp_path / 'unrelated'
    start = utc_now()
    for index, path in enumerate([root, root / 'inner', survivor]):
        store.declare(path, category='cache', cache_group='article', owner_id=f'item-{index}',
                      bytes=10, created_at=start + timedelta(seconds=index))
    assert store.sweep(cache_capacities={'article': 10}) == {'queued': 1}
    assert len(store.queue.pending_at(root)) == 1
    assert not store.queue.pending_at(survivor)
    with store.database.read() as connection:
        rows = connection.execute(f'SELECT location FROM {store.table}').fetchall()
    assert [row['location'] for row in rows] == [str(survivor)]


def test_generated_cleanup_and_path_owner_do_not_invert_locks(tmp_path, monkeypatch, record_property):
    """Real generated-file cleanup races an owner already holding paths.

    Observation only: the wrapper neither skips nor substitutes any SQL/lock.
    The other historical backend's identity is unknown; this owner is an
    isolated reproduction of the independently supported paths-first caller.
    """
    queue = cleanup.get_directory_cleanup_store()
    RetentionStore().install()
    root = tmp_path / 'generated'
    other = tmp_path / 'owner-tree'
    root.mkdir()
    other.mkdir()
    (root / 'data').write_text('runtime')
    paths_held, tail_requesting = Event(), Event()
    role = local()
    observations = []
    execute = PostgresConnection.execute

    def observed(connection, statement, parameters=None, **kwargs):
        name = getattr(role, 'name', '')
        if name and 'pg_advisory_xact_lock' in statement:
            pid = execute(connection, 'SELECT pg_backend_pid()').fetchone()[0]
            observations.append({'role': name, 'pid': pid, 'key': parameters[0]})
            if name == 'cleanup-tail' and parameters == (queue.lock_namespace + ':paths',):
                tail_requesting.set()
        return execute(connection, statement, parameters, **kwargs)

    monkeypatch.setattr(PostgresConnection, 'execute', observed)
    with queue.database.read() as connection:
        keys = {kind: connection.execute('SELECT hashtextextended(%s,0)',
                    ('"directory_lifecycle".cleanup:' + kind,)).fetchone()[0]
                for kind in ('init', 'paths')}
    record_property('historical_unprefixed_key_pairs', json.dumps({
        k: [(v >> 32) & 0xffffffff, v & 0xffffffff] for k, v in keys.items()}))

    def path_owner():
        role.name = 'path-owner'
        with queue.database.transaction() as connection:
            queue.lock(connection)
            paths_held.set()
            assert tail_requesting.wait(5), 'cleanup did not request paths'
            return enqueue_directory_cleanup(other, owner_id='owner',
                operation_id='owner-end', actor='alice', connection=connection)

    def cleanup_tail():
        role.name = 'cleanup-tail'
        assert paths_held.wait(5), 'owner did not acquire paths'
        return remove_generated(root, owner_id='test-run')

    errors, results = [], []
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(path_owner), pool.submit(cleanup_tail)]
        for job in jobs:
            try:
                results.append(job.result(timeout=15))
            except Exception as exc:
                errors.append(f'{type(exc).__name__}: {exc}')
    record_property('lock_requests', json.dumps(observations))
    assert not errors, errors
    assert results[1]['status'] == 'completed'
    assert not root.exists()
    assert queue.advance(results[0])['status'] == 'completed'
    assert not other.exists()
    assert all(row['status'] == 'completed' for row in queue.status())
    with queue.database.read() as connection:
        assert not connection.execute(f'SELECT 1 FROM {queue.reservations}').fetchall()


def test_installed_open_does_not_hold_initializer_lock():
    queue = cleanup.DirectoryCleanupStore()
    with queue.database.transaction() as connection:
        cleanup.DirectoryCleanupStore()
        with psycopg.connect(queue.database.dsn) as independent:
            assert independent.execute('SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))',
                                       (queue.lock_namespace + ':init',)).fetchone()[0]


def test_old_cleanup_table_requires_offline_migration():
    queue = cleanup.DirectoryCleanupStore()
    with pytest.raises(RuntimeError, match='offline maintenance'):
        with queue.database.transaction() as connection:
            connection.execute(f'CREATE TABLE {queue.lock_namespace} (id text)')
            cleanup.initialize_directory_schema(connection, queue.database.schema)


def test_concurrent_fresh_initializers_recheck_under_lock():
    queue = cleanup.DirectoryCleanupStore()
    schema = 'cleanup_cold_' + uuid4().hex
    from threading import Barrier
    barrier = Barrier(2)

    def install():
        with psycopg.connect(queue.database.dsn) as connection:
            barrier.wait(timeout=5)
            cleanup.initialize_directory_schema(connection, schema)
            cleanup.initialize_directory_schema(connection, schema)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(install) for _ in range(2)]
            for job in jobs:
                job.result(timeout=15)
        with queue.database.read() as connection:
            row = connection.execute('SELECT to_regclass(%s),to_regclass(%s)',
                (f'"{schema}".cleanup', f'"{schema}".path_reservations')).fetchone()
            assert row[0] is None and row[1] is not None
    finally:
        with queue.database.transaction() as connection:
            connection.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
