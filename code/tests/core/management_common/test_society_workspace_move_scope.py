"""PostgreSQL participant contract for binding changes during a directory move.

:module: platform.core
"""

from tests.support.resident_registration_resource_ack_test_support import registration  # noqa: F401 - fixture dependencies
from tests.support.society_workspace_move_scope_test_support import MOVING, OP, OTHER, prepare, setup
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import psycopg
import pytest

from management_common.directory.cleanup_store import get_directory_cleanup_store
from management_common.directory.dependencies import prepare_write
from management_portal.resources.workspace.store import get_workspace_store
from management_portal.society_service import state_store
from management_portal.society_service import workspace_dependencies as deps
from tests.support.isa_test_support import isolated_instruction_store  # noqa: F401








def insert(db, rid, wid):
    with db.transaction() as conn:
        get_directory_cleanup_store().lock(conn)
        prepare_write(conn)
        conn.execute("INSERT INTO resident_workspace_bindings VALUES (%s,%s,'purpose')", (rid, wid))


def terminal(db, phase):
    # The directory owner supplies its own journal reader and keeps the phase
    # change, reservations, and this release in the same transaction.
    with db.transaction() as conn:
        def read_journal(operation_id, *, connection):
            assert connection is conn
            return {'operation_id': operation_id, 'phase': phase, 'last_error': ''}
        deps.finish_workspace_move_scope(OP, read_journal=read_journal, connection=conn)


def test_writer_first_freezes_committed_relationship_and_move_first_rejects_old_writer(setup):
    db, rid = setup
    waiting = Event()
    def freeze():
        waiting.set()
        return prepare(db)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with db.transaction() as conn:
            insert(db, rid, MOVING)
            future = pool.submit(freeze)
            assert waiting.wait(timeout=5)
        assert future.result(timeout=5) == (MOVING,)
        with db.transaction() as conn:
            assert deps.verify_workspace_move_scope(OP, connection=conn) == (MOVING,)
            evidence = conn.execute("SELECT relations FROM workspace_move_scopes WHERE operation_id=%s", (OP,)).fetchone()[0]
            assert ['binding', MOVING, rid, 'purpose'] in evidence
            # A writer may have acquired a row lock when the directory decision starts.
            def edit():
                with db.transaction() as old:
                    old.execute("UPDATE resident_workspace_bindings SET purpose='late' WHERE workspace_id=%s", (MOVING,))
            with pytest.raises(psycopg.errors.SerializationFailure):
                pool.submit(edit).result(timeout=5)
    with pytest.raises(psycopg.errors.CheckViolation, match='reserved'), db.transaction() as conn:
        get_directory_cleanup_store().lock(conn)
        edit()
    insert(db, rid, OTHER)


@pytest.mark.parametrize('phase', ['completed', 'aborted'])
def test_only_safe_terminal_releases_persisted_scope(setup, phase):
    db, rid = setup
    with pytest.raises(RuntimeError, match='rollback'):
        with db.transaction() as conn:
            deps.prepare_workspace_move_scope(OP, [MOVING], connection=conn)
            raise RuntimeError('rollback')
    assert prepare(db) == prepare(db)
    with db.transaction() as conn:
        with pytest.raises(ValueError, match='identities changed'):
            deps.verify_workspace_move_scope(OP, workspace_ids=[OTHER], connection=conn)
        with pytest.raises(ValueError, match='another directory move'):
            deps.prepare_workspace_move_scope('other-op', [MOVING, OTHER], connection=conn)
    for unsafe in ('prepared', 'files_ready', 'committed', 'cancelled'):
        with pytest.raises(ValueError, match='safe terminal'):
            terminal(db, unsafe)
    with pytest.raises(psycopg.errors.CheckViolation):
        insert(db, rid, MOVING)
    terminal(db, phase)
    terminal(db, phase)
    insert(db, rid, MOVING)


def test_unrelated_resident_save_and_scoped_owned_reference_changes(setup):
    db, _ = setup
    rid = 'resident_112233445566'
    with db.transaction() as conn:
        get_directory_cleanup_store().lock(conn)
        prepare_write(conn)
        conn.execute('INSERT INTO residents(resident_id,owned_workspace_id) VALUES (%s,%s)', (rid, MOVING))
    prepare(db)
    with db.transaction() as conn:
        get_directory_cleanup_store().lock(conn)
        prepare_write(conn)
        conn.execute('UPDATE residents SET title=title WHERE resident_id=%s', (rid,))
    for query in (f"UPDATE residents SET owned_workspace_id='{OTHER}' WHERE resident_id=%s",
                  "DELETE FROM residents WHERE resident_id=%s"):
        with pytest.raises(psycopg.errors.CheckViolation, match='reserved'):
            with db.transaction() as conn:
                get_directory_cleanup_store().lock(conn)
                prepare_write(conn)
                conn.execute(query, (rid,))


@pytest.mark.parametrize("isolation", ["REPEATABLE READ", "SERIALIZABLE"])
def test_fixed_snapshot_writer_cannot_miss_new_scope(setup, isolation):
    db, rid = setup
    with ThreadPoolExecutor(max_workers=1) as pool:
        with pytest.raises(psycopg.errors.SerializationFailure):
            with db.transaction() as conn:
                conn.execute(f"SET TRANSACTION ISOLATION LEVEL {isolation}")
                conn.execute("SELECT count(*) FROM workspace_move_scopes")
                pool.submit(prepare, db).result(timeout=5)
                insert(db, rid, MOVING)


@pytest.mark.parametrize("isolation", ["REPEATABLE READ", "SERIALIZABLE"])
def test_fixed_snapshot_can_bind_an_unmoved_workspace(setup, isolation):
    db, rid = setup
    with ThreadPoolExecutor(max_workers=1) as pool, db.transaction() as conn:
        conn.execute(f"SET TRANSACTION ISOLATION LEVEL {isolation}")
        conn.execute("SELECT count(*) FROM workspace_move_scopes")
        pool.submit(prepare, db).result(timeout=5)
        insert(db, rid, OTHER)


def test_fixed_snapshot_removing_historical_binding_requires_visible_workspace(setup):
    from management_portal.resources.workspace.store import now
    db, rid = setup
    insert(db, rid, MOVING)
    store = get_workspace_store()
    with db.transaction() as conn:
        store.mark_deleted(MOVING, deleted_at=now(), deleted_by='test', connection=conn)
    with pytest.raises(psycopg.errors.SerializationFailure, match='absent in this snapshot'):
        with db.transaction() as conn:
            conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
            store.cleanup.lock(conn)
            conn.execute('DELETE FROM resident_workspace_bindings WHERE resident_id=%s AND workspace_id=%s',
                         (rid, MOVING))
    with db.transaction() as conn:
        store.cleanup.lock(conn)
        assert conn.execute('DELETE FROM resident_workspace_bindings WHERE resident_id=%s AND workspace_id=%s',
                            (rid, MOVING)).rowcount == 1


def test_install_upgrades_v2_and_prepare_checks_trigger_body_events_and_enabled_state(setup):
    db, _ = setup
    with db.transaction() as conn:
        for table in deps._BINDING_TABLES:
            conn.execute(f'DROP TRIGGER {deps._MOVE_FENCE} ON {table}')
        conn.execute(f'DROP FUNCTION {deps._MOVE_FENCE}()')
        conn.execute('DROP TABLE workspace_move_scopes')
        assert deps.workspace_binding_fence_installed(connection=conn)
        with pytest.raises(ValueError, match='v3'):
            deps.prepare_workspace_move_scope(OP, [MOVING], connection=conn)
        state_store.LineageDataStore._initialize(conn)
        conn.execute(f'ALTER TABLE residents DISABLE TRIGGER {deps._MOVE_FENCE}')
        with pytest.raises(ValueError, match='v3'):
            deps.prepare_workspace_move_scope(OP, [MOVING], connection=conn)
        deps.install_workspace_move_fence(conn)
        conn.execute(f'CREATE OR REPLACE FUNCTION {deps._MOVE_FENCE}() RETURNS trigger LANGUAGE plpgsql '
                     "AS 'BEGIN RETURN NULL; END'")
        with pytest.raises(ValueError, match='v3'):
            deps.prepare_workspace_move_scope(OP, [MOVING], connection=conn)
        deps.install_workspace_move_fence(conn)
        conn.execute(f'CREATE OR REPLACE TRIGGER {deps._MOVE_FENCE} AFTER INSERT OR UPDATE ON residents '
                     f'FOR EACH ROW EXECUTE FUNCTION {deps._MOVE_FENCE}()')
        conn.execute(f'ALTER TABLE residents ENABLE ALWAYS TRIGGER {deps._MOVE_FENCE}')
        with pytest.raises(ValueError, match='v3'):
            deps.prepare_workspace_move_scope(OP, [MOVING], connection=conn)
        deps.install_workspace_move_fence(conn)
        conn.execute('ALTER TABLE workspace_move_scopes SET UNLOGGED')
        with pytest.raises(ValueError, match='Durable'):
            deps.prepare_workspace_move_scope(OP, [MOVING], connection=conn)
        conn.execute('ALTER TABLE workspace_move_scopes SET LOGGED')
        assert deps.prepare_workspace_move_scope(OP, [MOVING], connection=conn) == (MOVING,)


def test_change_of_destination_resident_or_workspace_deletion_cannot_remove_scoped_binding(setup, tmp_path):
    from management_portal.resources.workspace.store import now
    from management_common.state import deletions
    from management_portal.society_service.resident.workspace_storage import cleanup_deleted_workspace_bindings
    db, rid = setup
    insert(db, rid, MOVING)
    other_rid = 'resident_123456abcdef'
    with db.transaction() as conn:
        prepare_write(conn)
        conn.execute('INSERT INTO residents(resident_id,owned_workspace_id) VALUES (%s,%s)', (other_rid, OTHER))
    prepare(db)
    store = get_workspace_store()
    # The registered location has already crossed the commit point.
    store.ensure(MOVING, str(tmp_path / 'moved'), move=True)
    with pytest.raises(psycopg.errors.CheckViolation, match='reserved'):
        with db.transaction() as conn:
            store.cleanup.lock(conn)
            conn.execute('UPDATE resident_workspace_bindings SET resident_id=%s WHERE resident_id=%s AND workspace_id=%s',
                         (other_rid, rid, MOVING))
    with db.transaction() as conn:
        store.mark_deleted(MOVING, deleted_at=now(), deleted_by='test', connection=conn)
        cause = deletions.get(conn, 'workspace', MOVING)['cause']
    with pytest.raises(psycopg.errors.CheckViolation, match='reserved'):
        with db.transaction() as conn:
            store.cleanup.lock(conn)
            cleanup_deleted_workspace_bindings([{'resource_id': MOVING}], cause)
    with db.transaction() as conn:
        assert deps.verify_workspace_move_scope(OP, connection=conn, workspace_ids=[MOVING]) == (MOVING,)


def test_restarted_directory_owner_keeps_scope_until_dependencies_finish(setup, tmp_path):
    from management_common.directory.move_store import DirectoryMoveStore
    from management_common.operation.errors import OperationError
    from management_portal.resources.directory_move_owner import relocate_nested

    db, rid = setup
    source, target = tmp_path / 'moving', tmp_path / 'target'
    source.mkdir()
    (source / 'data').write_text('asset')
    mover = DirectoryMoveStore()
    operation = mover.prepare(source, target, owner_id=MOVING, actor='test-owner', terminate=lambda _: None)
    with db.transaction() as conn:
        mover.commit(operation, connection=conn, update=relocate_nested)
    def interrupted(*args):
        raise RuntimeError('dependency unavailable')
    with pytest.raises(OperationError, match='dependency unavailable'):
        mover.finish(operation, dependencies=interrupted)
    assert mover.get(operation)['phase'] == 'committed'
    with pytest.raises(psycopg.errors.CheckViolation, match='reserved'):
        insert(db, rid, MOVING)
    restarted = DirectoryMoveStore()
    restarted.recover(dependencies=lambda *_: None)
    assert restarted.get(operation)['phase'] == 'completed'
    assert (target / 'data').read_text() == 'asset'
    insert(db, rid, MOVING)


def test_failed_rollback_retains_scope_until_original_directory_is_restored(setup, tmp_path):
    from management_common.directory.move_store import DirectoryMoveStore

    db, rid = setup
    source, target = tmp_path / 'moving', tmp_path / 'target'
    source.mkdir()
    (source / 'original').write_text('asset')
    mover = DirectoryMoveStore()
    op = mover.prepare(source, target, owner_id=MOVING, actor='test-owner', terminate=lambda _: None)
    source.mkdir()
    with pytest.raises(FileExistsError):
        mover.abort(op)
    with pytest.raises(psycopg.errors.CheckViolation, match='reserved'):
        insert(db, rid, MOVING)
    source.rmdir()
    DirectoryMoveStore().abort(op)
    assert mover.get(op)['phase'] == 'aborted'
    assert (source / 'original').read_text() == 'asset'
    insert(db, rid, MOVING)
