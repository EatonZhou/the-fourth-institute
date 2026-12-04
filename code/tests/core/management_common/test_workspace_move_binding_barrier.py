"""Move-source claims must also fence pre-upgrade binding writers.

This regression remains red until the binding owner supplies that guarantee.


:module: platform.core
"""
import pytest
import psycopg

from management_common.directory.cleanup_store import get_directory_cleanup_store
from management_common.directory.dependencies import prepare_write
from management_common.directory.move_store import DirectoryMoveStore
from management_portal.resources.workspace.store import get_workspace_store
from management_portal.society_service.state_store import get_lineage_data_store
from management_portal.society_service import workspace_dependencies
from tests.support.directory_fixture_support import directory_owners  # noqa: F401
from tests.support.isa_test_support import isolated_instruction_store  # noqa: F401
from tests.support.resident_registration_resource_ack_test_support import registration  # noqa: F401


@pytest.mark.parametrize('child', [False, True], ids=['source-root', 'source-child'])
@pytest.mark.parametrize('mutation', ['insert', 'delete', 'rebind', 'owned'])
def test_old_binding_writer_is_rejected_while_move_source_is_reserved(registration, tmp_path, child, mutation):
    resident, _ = registration
    rid = resident['resident_id']
    store = get_workspace_store()
    database = get_lineage_data_store().database
    source = tmp_path / 'source'
    source.mkdir()
    root = source / 'nested' if child else source
    root.mkdir(exist_ok=True)
    moving, other = 'workspace_aaaabbbbcccc', 'workspace_ddddeeeeffff'
    store.ensure(moving, str(root))
    store.ensure(other, str(tmp_path / 'outside'))
    if mutation in ('delete', 'rebind'):
        with database.transaction() as conn:
            get_directory_cleanup_store().lock(conn)
            prepare_write(conn)
            conn.execute('INSERT INTO resident_workspace_bindings VALUES (%s,%s,%s)',
                         (rid, moving, 'retained purpose'))
    with database.transaction() as conn:
        assert workspace_dependencies.workspace_binding_fence_installed(connection=conn)
    mover = DirectoryMoveStore()
    operation = mover.prepare(source, tmp_path / 'target', owner_id=moving,
                              actor='test-move-owner', terminate=lambda _: None)
    try:
        with database.read() as conn:
            assert mover.cleanup.reservations_at(root, connection=conn)
        assert mover.get(operation)['phase'] == 'files_ready'
        with pytest.raises((psycopg.errors.CheckViolation, psycopg.errors.SerializationFailure,
                            ValueError, PermissionError)):
            with database.transaction() as conn:
                prepare_write(conn)  # Old code already knows the v1 marker.
                if mutation == 'insert':
                    conn.execute('INSERT INTO resident_workspace_bindings VALUES (%s,%s,%s)', (rid, moving, 'late'))
                elif mutation == 'delete':
                    conn.execute('DELETE FROM resident_workspace_bindings WHERE resident_id=%s AND workspace_id=%s', (rid, moving))
                elif mutation == 'rebind':
                    conn.execute('UPDATE resident_workspace_bindings SET workspace_id=%s WHERE resident_id=%s AND workspace_id=%s',
                                 (other, rid, moving))
                else:
                    conn.execute('UPDATE residents SET owned_workspace_id=%s WHERE resident_id=%s', (moving, rid))
    finally:
        mover.abort(operation)
