"""Partial storage does not turn unrelated readers into migration owners.

:module: platform.data
:design: decision_71aa039e3211
"""
import psycopg
import pytest

from management_common.directory.cleanup_store import get_directory_cleanup_store
from management_common.directory.dependencies import prepare_write
from management_portal.society_service import workspace_dependencies as deps
from tests.support.isa_test_support import isolated_instruction_store  # noqa: F401
from tests.support.resident_registration_resource_ack_test_support import registration  # noqa: F401
from tests.support.society_workspace_move_scope_test_support import setup, MOVING, OTHER, OP, prepare  # noqa: F401


@pytest.mark.parametrize('missing', ['residents', 'resident_workspace_bindings'])
def test_partial_install_protects_remaining_table_and_cannot_authorize_retirement(setup, missing):
    db, rid = setup
    remaining = next(t for t in deps._BINDING_TABLES if t != missing)
    from management_portal.resources.workspace.store import get_workspace_store, now
    store = get_workspace_store()
    with db.transaction() as conn:
        store.cleanup.lock(conn)
        store.mark_deleted(OTHER, deleted_at=now(), deleted_by='test', connection=conn)
    with db.transaction() as conn:
        store.cleanup.lock(conn)
        conn.execute(f'ALTER TABLE {missing} RENAME TO saved_binding_table')
        for fence in (deps._BINDING_FENCE, deps._MOVE_FENCE):
            conn.execute(f'DROP TRIGGER {fence} ON {remaining}')
        deps.install_workspace_binding_fence(conn)
        deps.install_workspace_move_fence(conn)
        assert conn.execute('SELECT to_regclass(%s)', (missing,)).fetchone()[0] is None
        assert not deps.workspace_binding_fence_installed(connection=conn)
        with pytest.raises(ValueError, match='fence'):
            deps.prepare_workspace_move_scope(OP, [MOVING], connection=conn)
        # Old/raw writers to the surviving table still cannot bind a dead ID.
        with pytest.raises(psycopg.errors.CheckViolation, match='workspace_retired'):
            with conn.raw.transaction():
                prepare_write(conn)
                if remaining == 'residents':
                    conn.execute('UPDATE residents SET owned_workspace_id=%s WHERE resident_id=%s',
                                 (OTHER, rid))
                else:
                    conn.execute('INSERT INTO resident_workspace_bindings VALUES (%s,%s,%s)',
                                 (rid, OTHER, 'must fail'))
        conn.execute(f'ALTER TABLE saved_binding_table RENAME TO {missing}')
        assert deps.workspace_binding_fence_installed(connection=conn)


@pytest.mark.parametrize('reinstall', [False, True])
def test_move_scopes_survive_and_can_be_prepared_without_metadata(setup, reinstall):
    db, rid = setup
    prepare(db)
    with db.transaction() as conn:
        # Follow the binding writer's lock order before DDL and the reserved write.
        get_directory_cleanup_store().lock(conn)
        if reinstall:
            for table in deps._BINDING_TABLES:
                conn.execute(f'DROP TRIGGER {deps._MOVE_FENCE} ON {table}')
        deps.install_workspace_move_fence(conn)
        assert conn.execute("SELECT to_regclass('lineage_meta')").fetchone()[0] is None
        assert conn.execute('SELECT workspace_ids FROM workspace_move_scopes WHERE operation_id=%s',
                            (OP,)).fetchone()[0] == [MOVING]
        # The old scope stays authoritative even without the metadata table.
        with pytest.raises(psycopg.errors.CheckViolation, match='reserved'):
            with conn.raw.transaction():
                prepare_write(conn)
                conn.execute('INSERT INTO resident_workspace_bindings VALUES (%s,%s,%s)',
                             (rid, MOVING, 'must fail'))
        assert deps.prepare_workspace_move_scope('new-scope', [OTHER], connection=conn) == (OTHER,)
        assert conn.execute('SELECT count(*) FROM workspace_move_scopes').fetchone()[0] == 2
        assert conn.execute('SELECT count(*) FROM resident_workspace_bindings WHERE workspace_id=%s',
                            (MOVING,)).fetchone()[0] == 0
