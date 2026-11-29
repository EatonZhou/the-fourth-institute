"""An old instance's live Residents must have their computed owned Workspace.

:module: resident.identity
"""
import json
from pathlib import Path
import shutil
import pytest
from management_common.instance_manifest import load
from management_common.portal_database import portal_database, _database_schema
from scripts import instance_resident_relocation as migration
from scripts.instance_storage_migration import Move
from tests.cases.instance_test_support import write_instance

RID = 'resident_111111111111'
LID = 'lineage_222222222222'

@pytest.fixture
def instance(tmp_path, monkeypatch):
    root = write_instance(tmp_path / 'instance')
    monkeypatch.setenv('PORTAL_INSTANCE_ROOT', str(root))
    from tests.cases.registry_support import put_registry_document
    from management_portal import project_registry
    manifest = load(root)
    put_registry_document(project_registry.COLLECTION, project_registry.DOCUMENT_ID, {
        'schema_version': 1, 'projects': [{'id': key, 'path': 'projects:' + key, 'status': 'active'}
                                          for key in ('P', 'Other')]})
    return manifest


def setup_paths(instance, *, placed=False):
    old = instance.area('projects') / 'P/agents/Old_name/residents' / RID
    new = instance.area('projects') / f'P/agents/{LID}/residents' / RID
    physical = new if placed else old
    (physical / 'workspace').mkdir(parents=True)
    (physical / 'resident.md').write_text('identity')
    return old, new, [(RID, LID, 'P', instance.reference(old / 'workspace'))]


def seed_owner(*, resident=RID, lineage=LID):
    from management_common.directory_dependencies import prepare_write
    from tests.cases.directory_fixture_support import install_directory_owners
    from management_portal.society_service.directory_owner import record_lineage_directory
    from management_portal.resources.workspace_store import get_workspace_store
    from management_common.instance_manifest import current_instance
    database = install_directory_owners().database
    get_workspace_store().ensure('workspace_000000000000', str(current_instance().area('projects') / 'seed-workspace'))
    with database.transaction() as connection:
        prepare_write(connection)
        connection.execute('INSERT INTO lineages(lineage_id,project_id,directory_json) VALUES (%s,%s,%s::jsonb)',
                           (lineage, 'P', json.dumps({'owner_id': lineage})))
        connection.execute('INSERT INTO residents(resident_id,owned_workspace_id,directory_json) VALUES (%s,%s,%s::jsonb)',
                           (resident, 'workspace_000000000000', json.dumps({'owner_id': resident})))
        connection.execute("INSERT INTO lineage_nodes(node_id,lineage_id,node_type) VALUES (%s,%s,'resident')",
                           (resident, lineage))
        record_lineage_directory(connection, lineage, 'P', include_residents=True)
    return database


@pytest.mark.parametrize('placed', [False, True])
def test_old_named_and_already_moved_residents_are_planned(instance, placed):
    old, new, rows = setup_paths(instance, placed=placed)
    report = migration.plan(instance, rows)
    assert not report['conflicts']
    assert len(report['aliases' if placed else 'moves']) == 1


def test_membership_wins_over_a_different_lineage_directory(instance):
    old, new, rows = setup_paths(instance)
    other = old.parents[1].with_name('lineage_333333333333') / 'residents' / RID
    other.parent.mkdir(parents=True)
    old.rename(other)
    rows[0] = (*rows[0][:3], instance.reference(other / 'workspace'))
    report = migration.plan(instance, rows)
    assert not report['conflicts']
    assert report['moves'][0]['target'] == str(new)


def test_collision_or_missing_both_is_never_silently_accepted(instance):
    old, new, rows = setup_paths(instance)
    (old/'workspace').rmdir()
    assert migration.plan(instance,rows)['conflicts'][0]['reason']=='owned Workspace directory missing'
    (old/'workspace').mkdir()
    (new / 'workspace').mkdir(parents=True)
    assert migration.plan(instance, rows)['conflicts'][0]['reason'] == 'target exists'
    for path in (old, new):
        shutil.rmtree(path)
    assert migration.plan(instance, rows)['conflicts'][0]['reason'] == 'source and destination Workspace both missing'


def test_whole_upgrade_plans_using_future_lineage_prefix(instance):
    old, new, rows = setup_paths(instance)
    legacy_root = instance.area('projects') / 'P/knowledge_base/agents/Old_name'
    legacy_root.parent.mkdir(parents=True)
    old.parents[1].rename(legacy_root)
    rows[0] = (*rows[0][:3], str(legacy_root / 'residents' / RID / 'workspace'))
    report = migration.plan(instance, rows, [Move(str(legacy_root), str(old.parents[1]), 'project-lineage')])
    assert not report['conflicts']
    assert report['moves'][0]['source'] == str(old)
    assert report['moves'][0]['target'] == str(new)


def test_apply_moves_whole_folder_and_nested_current_registrations(instance, monkeypatch):
    old, new, rows = setup_paths(instance)
    seed_owner()
    from management_portal.resources.workspace_store import get_workspace_store
    workspace = get_workspace_store()
    wid = 'workspace_111111111111'
    workspace.ensure(wid, str(old / 'workspace'), owner_id=RID)
    schema = _database_schema('relocation_probe')
    database = portal_database(schema='relocation_probe')
    with database.transaction() as c:
        c.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
        c.execute(f'CREATE TABLE "{schema}".registrations (id TEXT PRIMARY KEY,path TEXT,data JSONB)')
        c.execute(f'INSERT INTO "{schema}".registrations VALUES (%s,%s,%s::jsonb)',
                  ('workspace-stable-id', instance.reference(old / 'workspace'),
                   json.dumps({'repo':str(old / 'workspace/repo'),'binding':'workspace-stable-id'})))
    sessions = []
    from management_portal import provider_session_relocation
    monkeypatch.setattr(provider_session_relocation, 'relocate_provider_sessions',
                        lambda old,new: sessions.append((old,new)) or {'errors':[],'conflicts':[]})
    outcome = migration.apply(instance, migration.plan(instance, rows))
    assert not old.exists() and (new / 'resident.md').read_text() == 'identity'
    assert len(outcome['directory_operations']) == 1
    from management_common.instance_locations import located_path
    assert located_path(workspace.rows([wid])[wid]['path']) == str(new / 'workspace')
    with database.snapshot() as c:
        row=c.execute(f'SELECT id,path,data FROM "{schema}".registrations').fetchone()
        assert row[0] == 'workspace-stable-id'
        assert row[1] == instance.reference(old / 'workspace')
        assert row[2] == {'repo':str(old / 'workspace/repo'),'binding':'workspace-stable-id'}
    assert sessions == [(old,new)]
    assert not migration.plan(instance, [(RID,LID,'P',instance.reference(new/'workspace'))])['residents']


def test_database_failure_reverses_directory_move(instance, monkeypatch):
    old, new, rows = setup_paths(instance)
    seed_owner()
    def fail(*args, **kwargs):
        raise RuntimeError('database unavailable')
    monkeypatch.setattr(migration, 'relocate_nested', fail)
    with pytest.raises(RuntimeError,match='database unavailable'):
        migration.apply(instance, migration.plan(instance, rows))
    assert (old/'resident.md').read_text()=='identity' and not new.exists()


@pytest.mark.parametrize('copy', [False, True])
def test_lineage_remainders_use_database_project_and_preserve_collisions(instance, monkeypatch, copy):
    old, new, rows = setup_paths(instance)
    report = migration.plan(instance, rows)
    old_root = old.parents[1]
    owner = 'lineage_444444444444'
    seed_owner(lineage=owner)
    (old_root/'lineage.json').write_text(json.dumps({'lineage_id':owner,'project_id':'STALE'}))
    (old_root/'shared').mkdir()
    (old_root/'shared'/'notes.md').write_text('keep')
    from management_portal.society_service.lineage_storage import lineage_folder_for_project
    real = lineage_folder_for_project(owner,'Other')
    real.mkdir(parents=True)
    (real/'LINEAGE.md').write_text('current')
    (old_root/'LINEAGE.md').write_text('historical')
    from management_portal.resources.workspace_store import get_workspace_store
    outer, inner = 'workspace_474f6ae2d98c', 'workspace_82f6953069ad'
    store = get_workspace_store()
    store.ensure(outer, str(old_root))
    store.ensure(inner, str(old_root/'shared'))
    target = instance.area('projects') / 'Other' / 'workspaces' / outer
    shutil.rmtree(old)
    remainder = migration.plan_remainders(instance,report,{owner:'Other',LID:'P'})
    assert not remainder['conflicts']
    assert [row['target'] for row in remainder['moves']] == [str(target.parent / inner), str(target)]
    from management_portal import provider_session_relocation
    monkeypatch.setattr(provider_session_relocation,'relocate_provider_sessions',lambda *a:{'errors':[],'conflicts':[]})
    if copy:
        from tests.cases.test_directory_move_users import cross_device
        cross_device(monkeypatch, old_root)
        cross_device(monkeypatch, old_root/'shared')
    receipt = migration.apply(instance,remainder)
    migration.finish_recorded_remainders(remainder, receipt)
    assert store.rows([inner])[inner]['path'] == str(target.parent / inner)
    if copy:
        from management_common.directory_move_store import DirectoryMoveStore
        queue = DirectoryMoveStore().cleanup
        task, = queue.status(owner_id=outer)
        assert task['operation_id'] == receipt['directory_operations'][1]
        queue.run_pending(cleanup_id=task['cleanup_id'], limit=1)
    assert not old_root.exists()
    assert (real/'LINEAGE.md').read_text()=='current'
    assert (target/'LINEAGE.md').read_text()=='historical'
    assert not (target/'shared').exists()
    assert (target.parent/inner/'notes.md').read_text()=='keep'


def test_multiple_old_folders_keep_separate_resource_directories(instance, monkeypatch):
    """多个旧目录归属同一 Lineage 时保留独立目录和内容，不合并登记身份。"""
    old,new,rows=setup_paths(instance)
    seed_owner()
    report=migration.plan(instance,rows)
    other=old.parents[1].with_name('Other_name')
    other.mkdir()
    for root in (old.parents[1],other):
        (root/'shared').mkdir()
        (root/'shared'/'same.md').write_text(root.name)
        (root/'lineage.json').write_text(json.dumps({'lineage_id':LID}))
    report['residents'].append({**report['residents'][0], 'source':str(other/'residents'/RID)})
    shutil.rmtree(old)
    from management_portal.resources.workspace_store import get_workspace_store
    store = get_workspace_store()
    paths_by_id = {'workspace_111111111111': old.parents[1], 'workspace_222222222222': other,
                   'workspace_333333333333': new.parents[1]}
    for identity, path in paths_by_id.items():
        store.ensure(identity, str(path))
    remainder=migration.plan_remainders(instance,report,{LID:'P'})
    assert not remainder['conflicts']
    from management_portal import provider_session_relocation
    monkeypatch.setattr(provider_session_relocation,'relocate_provider_sessions',lambda *a:{'errors':[],'conflicts':[]})
    migration.apply(instance,remainder)
    target=instance.area('projects')/'P'/'workspaces'
    assert (target/'workspace_111111111111'/'shared'/'same.md').read_text()=='Old_name'
    assert (target/'workspace_222222222222'/'shared'/'same.md').read_text()=='Other_name'
    assert not other.exists() and not old.parents[1].exists()
    assert {wid: row['path'] for wid, row in store.rows(list(paths_by_id)).items()} == {
        'workspace_111111111111': str(target/'workspace_111111111111'),
        'workspace_222222222222': str(target/'workspace_222222222222'),
        'workspace_333333333333': str(new.parents[1])}


def test_already_moved_owner_only_updates_registration(instance):
    old, new, rows = setup_paths(instance, placed=True)
    seed_owner()
    from management_portal.resources.workspace_store import get_workspace_store
    from management_common.directory_move_store import DirectoryMoveStore
    store = get_workspace_store()
    wid = 'workspace_111111111111'
    store.ensure(wid, str(old / 'workspace'), owner_id=RID)
    result = migration.apply(instance, migration.plan(instance, rows))
    operation = DirectoryMoveStore().get(result['directory_operations'][0])
    assert operation['mode'] == 'external' and operation['phase'] == 'completed'
    assert (new / 'resident.md').read_text() == 'identity'
    assert not DirectoryMoveStore().cleanup.pending_at(old)


def test_remainder_requires_registered_independent_root_and_project(instance):
    old, _, rows = setup_paths(instance)
    seed_owner()
    report = migration.plan(instance, rows)
    from management_portal.resources.workspace_store import get_workspace_store
    store = get_workspace_store()
    root = old.parents[1]
    store.ensure('workspace_123456abcdef', str(root / 'nested'))
    assert migration.plan_remainders(instance, report, {LID: 'P'})['conflicts']
    store.ensure('workspace_abcdef123456', str(root), owner_id=RID)
    assert migration.plan_remainders(instance, report, {LID: 'P'})['conflicts']
    assert migration.plan_remainders(instance, report, {LID: ''})['conflicts']
    assert root.is_dir()


@pytest.mark.parametrize('resident_only', [False, True])
def test_both_cli_modes_preflight_remainders_before_applying(instance, tmp_path, monkeypatch, resident_only, delayed_move_disconnect):
    from scripts import migrate_instance_lineages as cli
    instance.area('lineages').mkdir(parents=True, exist_ok=True)
    old, _, rows = setup_paths(instance)
    database = seed_owner()
    monkeypatch.setattr(cli, 'secret_environment', lambda *_: {'PORTAL_DATABASE_URL': database.dsn})
    monkeypatch.setattr(migration, 'resident_rows', lambda connection: rows)
    guards = []
    monkeypatch.setattr(cli, 'require_protected', lambda p: guards.append('protected'))
    monkeypatch.setattr(cli, 'require_offline', lambda i, running: guards.append('offline'))
    monkeypatch.setattr(cli, 'require_database_alone', lambda c: guards.append('alone'))
    report = tmp_path / 'report.json'
    args = ['--root', str(instance.root), '--report', str(report)]
    if resident_only:
        args.append('--resident-contract')
    cli.main(args)
    issue = json.loads(report.read_text())['lineage_remainders']
    assert issue['conflicts'] and not issue['moves']
    with pytest.raises(RuntimeError, match='conflict'):
        cli.main([*args, '--apply'])
    assert guards == ['protected', 'offline', 'alone'] and old.is_dir()
    from management_portal.resources.workspace_store import get_workspace_store
    wid = 'workspace_474f6ae2d98c'
    get_workspace_store().ensure(wid, str(old.parents[1]))
    (old.parents[1] / 'material').write_text('outer')
    cli.main(args)
    legacy = json.loads(report.read_text())
    legacy['lineage_remainders'].pop('layout')
    report.write_text(json.dumps(legacy))
    with pytest.raises(ValueError, match='legacy remainder plan'):
        cli.main([*args, '--apply', '--resume'])
    assert old.is_dir()
    cli.main([*args, '--apply'])
    frozen = json.loads(report.read_text())
    assert (instance.area('projects') / 'P/workspaces' / wid / 'material').read_text() == 'outer'
    cli.main([*args, '--apply', '--resume'])
    resumed = json.loads(report.read_text())
    assert resumed['remainder_outcome'] == frozen['remainder_outcome']


def test_idle_move_blocks_pending_writers_and_queue(monkeypatch):
    from types import SimpleNamespace
    from management_portal.society_service import directory_relocation, resident_lifecycle_domain as lifecycle
    from management_portal.society_service import workspace_dependencies, state_store

    for verdict in ('unknown', 'dependent'):
        monkeypatch.setattr(workspace_dependencies, 'pending_workspace_dependency', lambda *a, **kw: verdict)
        with pytest.raises(ValueError, match='Pending Workspace'):
            directory_relocation.require_workspace_move_dependencies(['workspace_111111111111'],
                connection=SimpleNamespace(in_transaction=True))
    monkeypatch.setattr(lifecycle, 'directory_execution_users', lambda *a: ([{'resident_id': RID}], []))
    monkeypatch.setattr(state_store, 'get_lineage_data_store', lambda: SimpleNamespace(
        resident_execution_record=lambda _: {'queue': [{'message_id': 'waiting'}]}))
    with pytest.raises(RuntimeError, match='queued execution'):
        lifecycle.require_idle_directory('/source')

def test_resume_legacy_committed_remainder_uses_saved_journal(instance):
    from management_common.directory_move_store import DirectoryMoveStore
    from scripts.migrate_instance_lineages import finish_remainders
    from scripts.instance_storage_migration import Report
    database = seed_owner()
    source = instance.area('projects') / 'P/agents/old'
    target = instance.area('projects') / 'P/agents' / LID / 'legacy-layout/old'
    source.mkdir(parents=True)
    (source / 'notes').write_text('preserved')
    op, _ = DirectoryMoveStore().move(source, target, actor='instance-layout-migration',
        owner_id=LID, database=database, update=lambda *a: None, terminate=lambda *a: None,
        dependencies=lambda *a: None)
    saved = {'lineage_remainders': {'conflicts': [], 'moves': [vars(Move(str(source), str(target), 'lineage-remainder'))],
             'aliases': [], 'owners': [{'source': str(source), 'lineage_id': LID}]},
             'remainder_outcome': {'directory_operations': [op]}}
    finish_remainders(instance, {}, {}, saved, Report('migration', str(instance.root), True), None)
    assert (target / 'notes').read_text() == 'preserved'
    assert not (instance.area('projects') / 'P/workspaces').exists()

def test_remainder_checks_occupied_target_and_revalidates_version(instance):
    from management_portal.resources.workspace_store import get_workspace_store
    old, _, rows = setup_paths(instance)
    seed_owner()
    root = old.parents[1]
    wid = 'workspace_474f6ae2d98c'
    store = get_workspace_store()
    store.ensure(wid, str(root))
    residents = migration.plan(instance, rows)
    target = instance.area('projects') / 'P/workspaces' / wid
    target.mkdir(parents=True)
    assert migration.plan_remainders(instance, residents, {LID: 'P'})['conflicts']
    target.rmdir()
    plan = migration.plan_remainders(instance, residents, {LID: 'P'})
    store.update_metadata(wid, title='Updated', expected_version=store.rows([wid])[wid]['updated_at'],
                          authorize=lambda *_: None)
    with pytest.raises(ValueError, match='changed'):
        migration.apply(instance, plan)
    assert root.is_dir() and not target.exists()

@pytest.mark.parametrize('position', ['ancestor', 'descendant'])
def test_remainder_target_rejects_overlapping_live_registration(instance, position):
    from management_portal.resources.workspace_store import get_workspace_store
    old, _, rows = setup_paths(instance)
    seed_owner()
    store = get_workspace_store()
    wid = 'workspace_111111111111'
    store.ensure(wid, str(old.parents[1]))
    target = instance.area('projects') / 'P/workspaces' / wid
    other = target / 'child' if position == 'descendant' else target.parent
    store.ensure('workspace_222222222222', str(other))
    report = migration.plan_remainders(instance, migration.plan(instance, rows), {LID: 'P'})
    assert report['conflicts'] and report['moves'] == [] and old.is_dir()


def test_new_source_child_after_planning_cannot_travel_with_parent(instance):
    from management_portal.resources.workspace_store import get_workspace_store
    old, _, rows = setup_paths(instance)
    seed_owner()
    store = get_workspace_store()
    root = old.parents[1]
    store.ensure('workspace_111111111111', str(root))
    plan = migration.plan_remainders(instance, migration.plan(instance, rows), {LID: 'P'})
    child = root / 'late'
    child.mkdir()
    store.ensure('workspace_222222222222', str(child))
    with pytest.raises(ValueError, match='remains nested'):
        migration.apply(instance, plan)
    assert child.is_dir() and not Path(plan['moves'][0]['target']).exists()


def test_remainder_resume_after_child_commit_uses_original_operation(instance, monkeypatch):
    from management_portal.resources.workspace_store import get_workspace_store
    from management_portal import provider_session_relocation
    from management_common.directory_move_store import DirectoryMoveStore
    old, _, rows = setup_paths(instance)
    seed_owner()
    root = old.parents[1]
    child = root / 'node-workspaces' / 'child'
    child.mkdir(parents=True)
    (child / 'value').write_text('child data')
    store = get_workspace_store()
    outer, inner = 'workspace_474f6ae2d98c', 'workspace_82f6953069ad'
    store.ensure(outer, str(root))
    store.ensure(inner, str(child))
    plan = migration.plan_remainders(instance, migration.plan(instance, rows), {LID: 'P'})
    operations = {owner['workspace_id']: migration.remainder_operation_id(owner) for owner in plan['owners']}
    monkeypatch.setattr(provider_session_relocation, 'relocate_provider_sessions',
                        lambda *args: {'errors': [], 'conflicts': []})
    move = DirectoryMoveStore.move
    def stop_before_parent(self, source, target, **kwargs):
        if kwargs['owner_id'] == outer:
            raise RuntimeError('simulated interruption before prepare')
        return move(self, source, target, **kwargs)
    with monkeypatch.context() as interrupted:
        interrupted.setattr(DirectoryMoveStore, 'move', stop_before_parent)
        with pytest.raises(RuntimeError, match='simulated interruption'):
            migration.apply(instance, plan)
    assert root.is_dir() and not child.exists()
    receipt = migration.apply(instance, plan)
    assert receipt['directory_operations'] == [operations[inner], operations[outer]]
    target = instance.area('projects') / 'P/workspaces'
    assert (target / inner / 'value').read_text() == 'child data'
    assert (target / outer).is_dir() and not (target / outer / 'node-workspaces/child').exists()

@pytest.fixture
def delayed_move_disconnect(monkeypatch):
    """Hold backend teardown behind a real PG gate, without delaying lock release."""
    import hashlib
    import time
    import psycopg
    from management_common import directory_move_store as owner

    database = portal_database(schema="relocation_probe")
    gate_key = int.from_bytes(hashlib.sha256(b'move-disconnect-test-gate').digest()[:8], 'big', signed=True)
    sessions = {}
    events = []
    original_init = owner._Writer.__init__
    original_close = psycopg.Connection.close
    with psycopg.connect(database.dsn, autocommit=True) as gate:
        gate.execute('SELECT pg_advisory_lock(%s)', (gate_key,))

        def register(writer, operation_id, session):
            original_init(writer, operation_id, session)
            sessions[id(session)] = operation_id

        def close(connection):
            operation_id = sessions.pop(id(connection), None)
            if operation_id is not None and not connection.closed:
                pid = connection.info.backend_pid
                held = gate.execute("SELECT count(*) FROM pg_locks WHERE pid=%s "
                    "AND locktype='advisory' AND granted", (pid,)).fetchone()[0]
                connection.pgconn.send_query(f'SELECT pg_advisory_lock({gate_key})'.encode())
                assert connection.pgconn.flush() == 0
                deadline = time.monotonic() + 5
                while not gate.execute("SELECT EXISTS(SELECT 1 FROM pg_locks WHERE pid=%s "
                    "AND locktype='advisory' AND NOT granted)", (pid,)).fetchone()[0]:
                    assert time.monotonic() < deadline, 'backend did not reach teardown barrier'
                original_close(connection)
                assert connection.closed
                events.append({'pid': pid, 'operation_id': operation_id, 'locks_at_close': held})
            else:
                original_close(connection)

        monkeypatch.setattr(owner._Writer, '__init__', register)
        monkeypatch.setattr(psycopg.Connection, 'close', close)
        try:
            yield events
        finally:
            gate.execute('SELECT pg_advisory_unlock(%s)', (gate_key,))
            print('MOVE_TEARDOWN_EVIDENCE', json.dumps(events))


@pytest.mark.parametrize('ending', [None, RuntimeError, SystemExit])
def test_move_unlocks_before_disconnect_and_preserves_active_owner(delayed_move_disconnect, ending):
    """Normal/error exits release only this writer's lock; active owners stay fenced."""
    from contextvars import Context
    from management_common.directory_move_store import DirectoryMoveStore, MoveWriterUnavailable

    mover = DirectoryMoveStore()
    operation = 'explicit-release-contract'
    failure = ending('original writer failure') if ending else None

    def enter():
        with mover.operation_lock(operation):
            pass

    def owned():
        with mover.operation_lock(operation):
            with pytest.raises(MoveWriterUnavailable, match='writer is active'):
                Context().run(enter)
            if failure is not None:
                raise failure

    if failure is None:
        owned()
    else:
        with pytest.raises(ending) as caught:
            owned()
        assert caught.value is failure
    enter()
    assert len(delayed_move_disconnect) == 2
    assert all(event['locks_at_close'] == 0 for event in delayed_move_disconnect)
