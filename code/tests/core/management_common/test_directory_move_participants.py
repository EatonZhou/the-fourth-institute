"""Real journal lifecycle enlists binding protection, including direct callers.

:module: platform.core
"""
import pytest
import psycopg

from management_common.directory.cleanup_store import get_directory_cleanup_store
from management_common.directory.dependencies import prepare_write
from management_common.directory.move_store import DirectoryMoveStore
from management_common.operation.errors import OperationError
from management_portal.resources.workspace.store import get_workspace_store
from management_portal.society_service.state_store import get_lineage_data_store
from tests.support.directory_fixture_support import directory_owners  # noqa: F401
from tests.support.isa_test_support import isolated_instruction_store  # noqa: F401
from tests.support.resident_registration_resource_ack_test_support import registration  # noqa: F401

WID = 'workspace_aaaabbbbcccc'


@pytest.fixture
def moving(registration, tmp_path):
    store = get_workspace_store()
    source, target = tmp_path / 'source', tmp_path / 'target'
    source.mkdir()
    (source / 'data').write_text('retained')
    store.ensure(WID, str(source))
    database = get_lineage_data_store().database
    rid = registration[0]['resident_id']

    def bind():
        with database.transaction() as c:
            get_directory_cleanup_store().lock(c)
            prepare_write(c)
            c.execute('INSERT INTO resident_workspace_bindings VALUES (%s,%s,%s)', (rid, WID, 'late'))

    def update(c, old, new):
        prepare_write(c)
        c.execute(f'UPDATE {store.table} SET path=%s WHERE workspace_id=%s', (str(new), WID))
        store.refresh_directory_dependency(WID, connection=c)

    return source, target, database, bind, update


def begin(moving):
    source, target, database, bind, update = moving
    mover = DirectoryMoveStore()
    op = mover.prepare(source, target, owner_id=WID, actor='test', terminate=lambda _: None)
    return mover, op


def test_commit_keeps_scope_until_dependencies_finish_after_restart(moving):
    source, target, database, bind, update = moving
    mover, op = begin(moving)
    database.write(lambda c: mover.commit(op, connection=c, update=update))
    with pytest.raises(psycopg.errors.CheckViolation):
        bind()
    def pending(*_):
        raise RuntimeError('dependency unavailable')
    with pytest.raises(OperationError, match='dependency unavailable'):
        mover.finish(op, dependencies=pending)
    with pytest.raises(psycopg.errors.CheckViolation):
        bind()
    restarted = DirectoryMoveStore()
    restarted.recover(dependencies=lambda *_: None)
    assert restarted.get(op)['phase'] == 'completed'
    assert (target / 'data').read_text() == 'retained' and not source.exists()
    bind()
    restarted.finish(op, dependencies=lambda *_: pytest.fail('replayed dependencies'))


def test_recovery_aborts_and_releases_only_after_restoration(moving):
    source, target, database, bind, update = moving
    mover, op = begin(moving)
    with pytest.raises(psycopg.errors.CheckViolation):
        bind()
    restarted = DirectoryMoveStore()
    restarted.recover(dependencies=lambda *_: pytest.fail('uncommitted dependencies'))
    assert restarted.get(op)['phase'] == 'aborted'
    assert (source / 'data').read_text() == 'retained' and not target.exists()
    bind()
    restarted.abort(op)


def test_failed_owner_commit_rolls_back_and_abort_releases(moving):
    source, target, database, bind, update = moving
    mover = DirectoryMoveStore()
    def failed(c, old, new):
        update(c, old, new)
        raise ValueError('owner failed')
    with pytest.raises(ValueError, match='owner failed'):
        mover.move(source, target, owner_id=WID, actor='test', terminate=lambda _: None,
                   database=database, update=failed, dependencies=lambda *_: None)
    assert (source / 'data').read_text() == 'retained' and not target.exists()
    assert get_workspace_store().rows([WID])[WID]['path'] == str(source)
    bind()


def test_missing_fence_rejects_before_files_or_claims(moving):
    source, target, database, bind, update = moving
    with database.transaction() as c:
        assert c.execute("SELECT tgenabled FROM pg_trigger WHERE tgrelid='resident_workspace_bindings'::regclass "
                         "AND tgname='workspace_binding_move_v3'").fetchone()[0] == 'A'
        c.execute('ALTER TABLE resident_workspace_bindings DISABLE TRIGGER workspace_binding_move_v3')
    try:
        mover = DirectoryMoveStore()
        with pytest.raises(ValueError, match='fence v3'):
            mover.prepare(source, target, owner_id=WID, actor='test', terminate=lambda _: None)
        assert source.exists() and not target.exists()
        with database.read() as c:
            assert not mover.cleanup.reservations_at(source, connection=c)
    finally:
        # The owner schema is reused by later cases; restore this deliberate
        # sabotage without asking runtime constructors to repair it.
        with database.transaction() as c:
            c.execute('ALTER TABLE resident_workspace_bindings ENABLE ALWAYS TRIGGER workspace_binding_move_v3')


def test_absent_participant_refuses_direct_prepare(moving, monkeypatch):
    from management_common.directory import move_store as directory_move_store
    source, target, database, bind, update = moving
    monkeypatch.delitem(directory_move_store._PARTICIPANTS, 'workspace')
    with pytest.raises(ValueError, match='participant is not installed'):
        begin(moving)
    assert source.exists() and not target.exists()


def test_cancelled_does_not_release_binding_scope(moving):
    source, target, database, bind, update = moving
    mover, op = begin(moving)
    database.write(lambda c: mover.commit(op, connection=c, update=update))
    with database.transaction() as c:
        mover.cleanup.lock(c)
        c.execute(f"UPDATE {mover.table} SET phase='cancelled' WHERE operation_id=%s", (op,))
    mover.recover(dependencies=lambda *_: None)
    mover.abort(op)
    with pytest.raises(psycopg.errors.CheckViolation):
        bind()


def test_external_move_enlists_same_scope(moving):
    source, target, database, bind, update = moving
    source.rename(target)
    def guarded(c, old, new):
        # Use the same TX savepoint: the SQL trigger rejects even the owner.
        with pytest.raises(psycopg.errors.CheckViolation):
            with c.raw.transaction():
                prepare_write(c)
                c.execute('DELETE FROM residents WHERE owned_workspace_id=%s', (WID,))
                c.execute('UPDATE residents SET owned_workspace_id=%s', (WID,))
        return update(c, old, new)
    mover = DirectoryMoveStore()
    op, _ = mover.register_external_move(source, target, owner_id=WID, actor='test',
        database=database, update=guarded, dependencies=lambda *_: None)
    assert mover.get(op)['phase'] == 'completed'
    bind()


def test_only_owner_transaction_can_enlist_identity_in_prepared_move(moving):
    from management_common.directory.move_store import MoveWriterUnavailable
    from management_common.postgres.database import PostgresConnection, _portal_row_factory
    source, target, database, _, update = moving
    mover = DirectoryMoveStore()

    def enlist(connection, old, new):
        mover.require_identity_transfer(connection, WID, old, new)
        mover.require_identity_move_writer(connection, [old, new])
        # Same process, thread, operation ID and live session lease; a second
        # transaction still cannot publish either this home or an overlapping one.
        with psycopg.connect(database.dsn, row_factory=_portal_row_factory) as raw:
            other = PostgresConnection(raw)
            assert connection.execute('SELECT pg_backend_pid()').fetchone()[0] != raw.info.backend_pid
            with pytest.raises(MoveWriterUnavailable, match='transaction'):
                mover.require_identity_transfer(other, WID, old, new)
            with pytest.raises(MoveWriterUnavailable, match='transaction'):
                mover.require_identity_move_writer(other, [old / 'member'])
        return update(connection, old, new)

    operation, _ = mover.move(source, target, owner_id=WID, actor='test', terminate=lambda *_: None,
                              database=database, update=enlist, dependencies=lambda *_: None)
    assert mover.get(operation)['phase'] == 'completed'
    assert (target / 'data').read_text() == 'retained'
