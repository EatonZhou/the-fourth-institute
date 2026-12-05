"""Creation owns complete immutable declarations and target/staging correlation.

:module: platform.core
"""
import json

import pytest

from management_portal.resources.creation import (
    Creation, CreationDependencyUnknown, creation_dependency_record,
    creation_operation_key, pending_creation_workspace_dependency,
)
from tests.support.workspace_redirected_retirement_test_support import workspace, resource_workspace, prepare, call
from tests.support.workspace_rename_test_support import WID

CHILD = 'workspace_111111111111'
RID = 'resident_abc012345678'


def operation(dependencies=None):
    return Creation(RID, actor='alice', payload={'frozen': True}, operation_id='dependency-case',
                    workspace_dependencies=dependencies)


def test_declaration_precedes_claims_and_staging_has_same_owner(workspace, monkeypatch):
    prepare(workspace)
    creation = operation([WID, WID])
    target = workspace.root / 'new-child'
    original = creation.queue.reserve
    claims = []
    def reserve(path, *, operation_id, purpose, connection):
        row = creation_dependency_record(creation.key, connection=connection)
        assert row['workspace_dependencies'] == {'version': 1, 'workspace_ids': [WID]}
        claims.append(operation_id)
        return original(path, operation_id=operation_id, purpose=purpose, connection=connection)
    monkeypatch.setattr(creation.queue, 'reserve', reserve)
    with creation.prepare([(target, 'directory')]):
        creation.publish(lambda _index, path: (path / 'payload').write_text('new contents'))
        with creation.db.transaction() as connection:
            row = creation_dependency_record(creation.key, connection=connection)
            stage = next(key for key in row['claim_operation_ids'] if key != creation.key)
            assert creation_dependency_record(stage, connection=connection) == row
            assert row['payload'] == {'frozen': True}
            creation.assert_workspace_dependencies([WID], connection=connection)
        assert creation.key == creation_operation_key('alice', 'dependency-case')
    assert len(claims) >= 2


@pytest.mark.parametrize('original,next_value', [(None, []), ([], [WID]), ([WID], [])])
def test_unfinished_retry_cannot_backfill_or_change_declaration(workspace, original, next_value):
    prepare(workspace)
    creation = operation(original)
    with creation.prepare([(workspace.root / 'new', 'directory')]):
        pass
    with creation.db.read() as connection:
        before = dict(connection.execute(f'SELECT * FROM {creation.table}').fetchone())
    with pytest.raises(CreationDependencyUnknown, match='declaration changed'):
        with operation(next_value).prepare([(workspace.root / 'new', 'directory')]):
            pytest.fail('changed declaration admitted')
    with creation.db.read() as connection:
        after = dict(connection.execute(f'SELECT * FROM {creation.table}').fetchone())
    assert after == before


def test_same_declaration_retry_and_actual_subset(workspace):
    prepare(workspace)
    with operation([WID]).prepare([(workspace.root / 'new', 'directory')]):
        pass
    creation = operation([WID, WID])
    with creation.prepare([(workspace.root / 'new', 'directory')]):
        with creation.db.transaction() as connection:
            creation.assert_workspace_dependencies([WID], connection=connection)
            with pytest.raises(ValueError, match='exceed declared'):
                creation.assert_workspace_dependencies([WID, CHILD], connection=connection)


@pytest.mark.parametrize('changed_kind', [False, True])
def test_unfinished_retry_requires_original_target_and_kind(workspace, changed_kind):
    prepare(workspace)
    target = workspace.root / 'original'
    with operation([WID]).prepare([(target, 'directory')]):
        pass
    replay_target = target if changed_kind else workspace.root / 'other'
    replay_kind = 'file' if changed_kind else 'directory'
    with pytest.raises(ValueError, match='original artifact'):
        with operation([WID]).prepare([(replay_target, replay_kind)]):
            pytest.fail('changed artifact was admitted')
    assert not target.exists() and not replay_target.exists()


def test_retired_dependency_rejected_before_claim_or_files(workspace):
    prepare(workspace)
    call(workspace).raise_for_error()
    creation = operation([WID])
    target = workspace.root / 'new'
    with pytest.raises(ValueError, match='dependency was retired'):
        with creation.prepare([(target, 'directory')]):
            pytest.fail('retired dependency admitted')
    assert not target.exists()
    with creation.db.read() as connection:
        assert creation_dependency_record(creation.key, connection=connection) is None
        assert not connection.execute(f'SELECT 1 FROM {creation.queue.reservations} '
                                      'WHERE operation_id=%s', (creation.key,)).fetchone()


@pytest.mark.parametrize('document', [
    {'version': 1},
    {'workspace_ids': None},
    {'workspace_ids': [WID, WID]},
    {'version': 1, 'workspace_ids': 'workspace_111111111111'},
    {'version': 1, 'workspace_ids': [], 'complete': False},
])
def test_corrupt_declaration_is_unknown_not_empty(workspace, document):
    prepare(workspace)
    creation = operation([])
    with creation.prepare([(workspace.root / 'new', 'directory')]):
        pass
    with creation.db.transaction() as connection:
        connection.execute(f'UPDATE {creation.table} SET workspace_dependencies=%s::jsonb',
                           (json.dumps(document),))
        with pytest.raises(CreationDependencyUnknown, match='declaration is invalid'):
            creation_dependency_record(creation.key, connection=connection)


def test_registration_rechecks_immutable_declaration_in_same_transaction(workspace):
    prepare(workspace)
    creation = operation([WID])
    target = workspace.root / 'new'
    with creation.prepare([(target, 'directory')]):
        creation.publish(lambda _index, path: (path / 'payload').write_text('preserve'))
        with creation.db.transaction() as connection:
            connection.execute(f'UPDATE {creation.table} SET workspace_dependencies=%s::jsonb',
                               (json.dumps({'version': 1, 'workspace_ids': []}),))
        with pytest.raises(CreationDependencyUnknown, match='missing or changed'):
            with creation.db.transaction() as connection, creation.registration(connection):
                pytest.fail('changed declaration committed')
        with creation.db.read() as connection:
            assert connection.execute(f'SELECT 1 FROM {creation.queue.reservations} '
                                      'WHERE operation_id=%s', (creation.key,)).fetchone()
            assert not creation_dependency_record(creation.key, connection=connection)['completed']
    assert (target / 'payload').read_text() == 'preserve'


def test_workspace_materialize_forwards_dependency_without_changing_payload(workspace):
    from management_portal.resources.workspace.creation_store import WorkspaceCreationStore
    prepare(workspace)
    row, _ = WorkspaceCreationStore().materialize(path=workspace.root / 'copy', actor='alice',
        operation_id='dependency-copy', contents={'source': 'frozen'},
        initialize=lambda stage, _effects: (stage / 'file.txt').write_text('copy'),
        workspace_dependencies=[WID])
    creation = operation()
    with creation.db.transaction() as connection:
        evidence = creation_dependency_record(creation_operation_key('alice', 'workspace:dependency-copy'),
                                              connection=connection)
    assert evidence['completed'] and evidence['resource_id'] == row['workspace_id']
    assert evidence['workspace_dependencies'] == {'version': 1, 'workspace_ids': [WID]}
    assert 'workspace_dependencies' not in evidence['payload']


def test_malformed_staging_correlation_is_unknown(workspace):
    prepare(workspace)
    creation = operation([])
    with creation.prepare([(workspace.root / 'new', 'directory')]):
        pass
    with creation.db.transaction() as connection:
        connection.execute(f"UPDATE {creation.table} SET artifacts=jsonb_set(artifacts, '{{0,stage_operation}}', '42')")
        with pytest.raises(CreationDependencyUnknown, match='artifact correlation'):
            creation_dependency_record(creation.key, connection=connection)


def test_workspace_unknown_copy_cannot_resume_without_declaration(workspace):
    from management_portal.resources.workspace.creation_store import WorkspaceCreationStore
    prepare(workspace)
    store = WorkspaceCreationStore()
    arguments = dict(path=workspace.root / 'unknown-copy', actor='alice',
                     operation_id='unknown-copy', contents={'source': WID})
    def interrupted(stage, effects):
        (stage / 'original.txt').write_text('preserve staged contents')
        raise RuntimeError('interrupted copy')
    with pytest.raises(RuntimeError, match='interrupted copy'):
        store.materialize(**arguments, initialize=interrupted)
    creation = operation()
    key = creation_operation_key('alice', 'workspace:unknown-copy')
    with creation.db.read() as connection:
        before = creation_dependency_record(key, connection=connection)
    assert before['workspace_dependencies'] is None
    with pytest.raises(ValueError, match='declaration changed'):
        store.materialize(**arguments,
            initialize=lambda *args: pytest.fail('unknown copy must not publish'),
            workspace_dependencies=[WID])
    with creation.db.read() as connection:
        assert creation_dependency_record(key, connection=connection) == before
    assert not arguments['path'].exists()


def test_workspace_declared_copy_resumes_and_completed_retry_keeps_identity(workspace):
    from management_portal.resources.workspace.creation_store import WorkspaceCreationStore
    prepare(workspace)
    store = WorkspaceCreationStore()
    arguments = dict(path=workspace.root / 'declared-copy', actor='alice',
                     operation_id='declared-copy', contents={'source': WID},
                     workspace_dependencies=[WID])
    def interrupted(stage, effects):
        raise RuntimeError('interrupted declared copy')
    with pytest.raises(RuntimeError, match='interrupted declared copy'):
        store.materialize(**arguments, initialize=interrupted)
    row, _ = store.materialize(**arguments,
        initialize=lambda stage, effects: (stage / 'copied.txt').write_text('same request'))
    again, _ = store.materialize(**arguments,
        initialize=lambda *args: pytest.fail('completed copy must not run twice'))
    assert again == row
    assert (arguments['path'] / 'copied.txt').read_text() == 'same request'
    with pytest.raises(ValueError, match='different arguments'):
        store.materialize(**{**arguments, 'contents': {'source': CHILD}}, initialize=interrupted)
    creation = operation()
    with creation.db.read() as connection:
        evidence = creation_dependency_record(creation_operation_key('alice', 'workspace:declared-copy'), connection=connection)
    assert evidence['completed']
    assert evidence['workspace_dependencies'] == {'version': 1, 'workspace_ids': [WID]}


def test_completed_workspace_with_null_declaration_remains_idempotent(workspace):
    from management_portal.resources.workspace.creation_store import WorkspaceCreationStore
    prepare(workspace)
    store = WorkspaceCreationStore()
    arguments = dict(path=workspace.root / 'completed-copy', actor='alice',
                     operation_id='completed-copy', contents={'source': WID})
    row, _ = store.materialize(**arguments,
        initialize=lambda stage, effects: (stage / 'copied.txt').write_text('retained'))
    creation = operation()
    key = creation_operation_key('alice', 'workspace:completed-copy')
    with creation.db.read() as connection:
        before = creation_dependency_record(key, connection=connection)
    assert before['completed'] and before['workspace_dependencies'] is None
    again, _ = store.materialize(**arguments, workspace_dependencies=[WID],
        initialize=lambda *args: pytest.fail('completed original must not run again'))
    assert again == row
    with creation.db.read() as connection:
        assert creation_dependency_record(key, connection=connection) == before
    assert (arguments['path'] / 'copied.txt').read_text() == 'retained'


@pytest.mark.parametrize('label', [None, True, 999, 'arbitrary'])
@pytest.mark.parametrize('ids', [[], [WID]])
def test_dependency_labels_do_not_change_reader_or_retry(workspace, label, ids):
    prepare(workspace)
    creation = operation(ids)
    target = workspace.root / 'label-test'
    with creation.prepare([(target, 'directory')]):
        pass
    declaration = {'workspace_ids': ids}
    if label is not None:
        declaration['version'] = label
    with creation.db.transaction() as connection:
        connection.execute(f'UPDATE {creation.table} SET workspace_dependencies=%s::jsonb WHERE operation_id=%s',
                           (json.dumps(declaration), creation.key))
        assert creation_dependency_record(creation.key, connection=connection)['workspace_dependencies'] == declaration
        assert pending_creation_workspace_dependency(WID, connection=connection) == ('dependent' if ids else 'independent')
    retry = operation(ids)
    with retry.prepare([(target, 'directory')]):
        with retry.db.transaction() as connection:
            retry.assert_workspace_dependencies(ids, connection=connection)
            assert creation_dependency_record(retry.key, connection=connection)['workspace_dependencies'] == declaration


@pytest.mark.isolated_storage_shape
def test_offline_migration_upgrades_columns_and_retires_only_move_epoch(workspace):
    from scripts.migrate_creation_workspace_dependencies import run
    from management_common.portal.database import _database_schema

    prepare(workspace)
    creation = operation()
    meta = f'"{_database_schema("society")}".lineage_meta'
    with creation.db.transaction() as conn:
        conn.execute(f'ALTER TABLE {creation.table} DROP COLUMN created_at, DROP COLUMN expiry_review, '
                     'DROP COLUMN society_checkpoint, DROP COLUMN workspace_dependencies')
        conn.execute(f"CREATE TABLE IF NOT EXISTS {meta}(key text PRIMARY KEY,value text NOT NULL)")
        conn.execute(f"INSERT INTO {meta} VALUES ('workspace_binding_move_epoch','0'), ('keep-me','value')")
    assert run(apply=False)['epoch_rows_removed'] == 1
    with creation.db.read() as conn:
        assert conn.execute(f"SELECT value FROM {meta} WHERE key='workspace_binding_move_epoch'").fetchone()[0] == '0'
    assert run(apply=True)['epoch_rows_removed'] == 1
    assert run(apply=True) == dict(resident_declarations=0, copy_declarations=0, epoch_rows_removed=0)
    with creation.prepare([(workspace.root / 'after-upgrade', 'directory')]):
        with creation.db.read() as conn:
            row = conn.execute(f'SELECT * FROM {creation.table} WHERE operation_id=%s', (creation.key,)).fetchone()
            assert row['created_at'] and row['expiry_review'] is None and row['society_checkpoint'] is None
            assert conn.execute(f"SELECT value FROM {meta} WHERE key='keep-me'").fetchone()[0] == 'value'


def test_offline_migration_requires_original_owner_evidence(workspace):
    from scripts.migrate_creation_workspace_dependencies import run

    prepare(workspace)
    creation = operation()
    with creation.prepare([(workspace.root / 'unmatched', 'directory')]):
        pass
    with pytest.raises(ValueError, match='No matching frozen Resident bindings'):
        run(apply=True)
    with creation.db.read() as conn:
        row = creation_dependency_record(creation.key, connection=conn)
        assert row['workspace_dependencies'] is None
        assert not row['completed'] and not row['aborted']
