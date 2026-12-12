"""Directory category expiry and durable retry use the isolated PostgreSQL.

:module: operations.test-framework
:design: decision_4aa13bc21e8e

:feature: workbench
"""
from tests.support.directory_task_support import run_directory_tasks
from tests.support.runtime_configuration_support import configure_runtime, configure_service_mode, configure_socket, configure_option
from management_common.runtime_configuration import configuration
from pathlib import Path
from datetime import datetime, timedelta, timezone
from threading import Event

import pytest

from management_common.resource.lifecycle import LifecycleStore, lifecycle_scope, record_allocation
from management_common.tasks import business_tasks
from management_portal.features.test_framework.records import RunRecords
from tests.support.directory_fixture_support import directory_owners  # noqa: F401


@pytest.mark.parametrize('routing', [None, 'local'])
def test_maintenance_script_routes_recovery_to_running_owners(monkeypatch, routing):
    from scripts import directory_retention
    from management_portal.workbench.integration import directory_maintenance
    from management_portal.hatg.routing import routing_mode

    if routing is None:
        configure_runtime(isa_routing='socket')
    else:
        configure_runtime(isa_routing=routing)

    def recover():
        assert routing_mode() == 'socket'
        return {'ok': True}

    monkeypatch.setattr(directory_maintenance, 'run', recover)
    assert directory_retention.main([]) == 0


def test_maintenance_installation_plan_does_not_start_recovery(monkeypatch):
    from scripts import directory_retention
    from management_portal.workbench.integration import directory_maintenance
    configure_runtime(isa_routing='local')
    monkeypatch.setattr(directory_maintenance, 'run', lambda: pytest.fail('plan started maintenance'))
    assert directory_retention.main(['--installation-plan']) == 0


def test_background_allocations_keep_run_ownership(tmp_path):
    store = LifecycleStore()
    scope = store.open(str(tmp_path), actor='alice', run_id='testrun_0123456789abcdef', case_id='case')
    done = Event()
    errors = []
    def allocate():
        record_allocation('workspace_0123456789ab')
        done.set()
    with lifecycle_scope(scope, actor='alice'):
        business_tasks.start('retention-background', allocate, on_error=errors.append)
        assert done.wait(5)
    assert not errors
    assert store.pending(scope) == ['workspace_0123456789ab']


def test_completed_records_survive_count_limit(tmp_path):
    records = RunRecords(tmp_path / 'runs.json')
    identifiers = []
    for _ in range(102):
        run_id = records.create({}, 'alice')['run_id']
        records.update(run_id, {'status': 'passed', 'finished_at': datetime.now(timezone.utc).isoformat()})
        identifiers.append(run_id)
    assert records.run_ids() == set(identifiers)


def test_expiry_queues_in_same_transaction_and_retries(tmp_path, monkeypatch):
    from management_common.directory.retention import RetentionStore
    from management_common.directory import cleanup_store as cleanup
    now = datetime.now(timezone.utc)
    store = RetentionStore()
    path = tmp_path / 'job-output'
    path.mkdir()
    store.declare(path, category='background', owner_id='job_1', finished_at=now-timedelta(days=8))
    with pytest.raises(RuntimeError):
        with store.database.transaction() as connection:
            store.release_owner('job_1', connection=connection)
            raise RuntimeError('owner transaction rolled back')
    assert not store.queue.status() and path.exists()
    assert store.sweep(now=now)['queued'] == 1
    queue = cleanup.get_directory_cleanup_store()
    remove = cleanup.remove_path
    def busy(path):
        raise PermissionError('occupied')
    monkeypatch.setattr(cleanup, 'remove_path', busy)
    assert run_directory_tasks(queue)[0]['status'] == 'retry'
    assert path.exists()
    with queue.database.transaction() as connection:
        connection.execute(f"""UPDATE {queue.tasks} SET next_attempt_at=clock_timestamp() WHERE task_id IN (SELECT cleanup_id FROM {queue.rows})""")
    monkeypatch.setattr(cleanup, 'remove_path', remove)
    assert run_directory_tasks(cleanup.DirectoryCleanupStore())[0]['status'] == 'completed'
    assert not path.exists()


@pytest.mark.parametrize('category,days', [('runtime_tmp', 0), ('test_evidence', 7), ('background', 7), ('provider_session', 30)])
def test_category_expiry_requires_confirmed_end(tmp_path, category, days):
    from management_common.directory.retention import RetentionStore
    store = RetentionStore()
    now = datetime.now(timezone.utc)
    path = tmp_path / category
    path.mkdir()
    store.declare(path, category=category, owner_id='operation', created_at=now-timedelta(days=100))
    assert store.sweep(now=now)['queued'] == 0
    store.finish('operation', at=now)
    assert store.sweep(now=now+timedelta(days=days)-timedelta(seconds=1))['queued'] == 0
    assert store.sweep(now=now+timedelta(days=days))['queued'] == 1
    run_directory_tasks(store.queue)
    assert not path.exists()


def test_upload_use_and_object_delete(tmp_path):
    from management_common.directory.retention import RetentionStore
    store = RetentionStore()
    now = datetime.now(timezone.utc)
    for name in ('unused', 'used'):
        path = tmp_path / name
        path.mkdir()
        store.declare(path, category='unused_upload', owner_id=name, created_at=now-timedelta(days=8))
    store.used(tmp_path / 'used', owner_id='message')
    store.sweep(now=now)
    run_directory_tasks(store.queue)
    assert not (tmp_path / 'unused').exists()
    assert (tmp_path / 'used').exists()
    store.release_owner('message')
    run_directory_tasks(store.queue)
    assert not (tmp_path / 'used').exists()


@pytest.mark.parametrize('release', ['expiry', 'owner', 'capacity'])
@pytest.mark.empty_execution_registrations
def test_explicit_retention_install_preserves_rows_and_cleanup(tmp_path, release):
    from management_common.directory.retention import RetentionStore
    from management_common.directory.cleanup_store import install_directory_storage
    install_directory_storage()
    store = RetentionStore()
    now = datetime.now(timezone.utc)
    category = {'expiry': 'unused_upload', 'owner': 'object_data', 'capacity': 'cache'}[release]
    paths = [tmp_path / 'first', tmp_path / 'second']
    for path in paths:
        path.write_bytes(b'data')
        store.declare(path, category=category, owner_id='owner', bytes=4,
                      cache_group='sample', created_at=now-timedelta(days=8))
    with store.database.transaction() as connection:
        before = connection.execute(f'SELECT * FROM {store.table} ORDER BY location').fetchall()
    install_directory_storage()
    with store.database.read() as connection:
        assert connection.execute(f'SELECT * FROM {store.table} ORDER BY location').fetchall() == before
    for path in paths:
        # A retry with a new timestamp must retain the original deadline.
        store.declare(path, category=category, owner_id='owner', created_at=now)
    with store.database.read() as connection:
        assert connection.execute(f'SELECT * FROM {store.table} ORDER BY location').fetchall() == before
    if release == 'expiry':
        assert store.sweep(now=now)['queued'] == 2
    elif release == 'owner':
        assert store.release_owner('owner') == 2
    else:
        assert store.sweep(cache_capacities={'sample': 0})['queued'] == 2
    run_directory_tasks(store.queue)
    assert all(not path.exists() for path in paths)








def test_cache_capacity_uses_last_access_not_age(tmp_path):
    from management_common.directory.retention import RetentionStore
    store = RetentionStore()
    now = datetime.now(timezone.utc)
    for number in range(3):
        path = tmp_path / str(number)
        path.write_bytes(b'1234')
        store.declare(path, category='cache', owner_id=str(number), bytes=4, cache_group='images',
                      created_at=now+timedelta(seconds=number))
    store.touch(tmp_path / '0', at=now+timedelta(seconds=10))
    assert store.sweep(cache_capacities={'images': 8})['queued'] == 1
    run_directory_tasks(store.queue)
    assert (tmp_path / '0').exists() and not (tmp_path / '1').exists() and (tmp_path / '2').exists()


def test_test_evidence_expires_from_finished_time_and_retry_survives_index(tmp_path, monkeypatch):
    from management_common.directory import cleanup_store as cleanup
    now = datetime.now(timezone.utc)
    records = RunRecords(tmp_path / 'runs.json')
    old = records.create({}, 'alice')['run_id']
    live = records.create({}, 'alice')['run_id']
    records.update(old, {'status': 'passed', 'finished_at': (now-timedelta(days=8)).isoformat()})
    root = tmp_path / 'run-artifacts'
    evidence = root / old
    evidence.mkdir(parents=True)
    (evidence / 'screen.png').write_bytes(b'png')
    assert records.expire(root, now=now) == [old]
    assert records.run_ids() == {live}
    remove = cleanup.remove_path
    monkeypatch.setattr(cleanup, 'remove_path', lambda p: (_ for _ in ()).throw(PermissionError('busy')))
    queue = cleanup.get_directory_cleanup_store()
    assert all(item['status'] == 'retry' for item in run_directory_tasks(queue))
    assert evidence.exists()
    with queue.database.transaction() as connection:
        connection.execute(f"""UPDATE {queue.tasks} SET next_attempt_at=clock_timestamp() WHERE task_id IN (SELECT cleanup_id FROM {queue.rows})""")
    monkeypatch.setattr(cleanup, 'remove_path', remove)
    assert all(item['status'] == 'completed' for item in run_directory_tasks(cleanup.DirectoryCleanupStore()))
    assert not evidence.exists()


def test_script_outputs_expire_after_seven_days():
    from management_portal.society_service.script_runs import store
    now = datetime.now(timezone.utc)
    store.admit({'script_run_id': 'script_run_retention', 'status': 'succeeded', 'notified': True,
                 'started_at': (now-timedelta(days=9)).isoformat(), 'finished_at': (now-timedelta(days=8)).isoformat()})
    assert store.expire_artifacts('script_run_retention')
    assert not store.delete_expired('script_run_retention')


def test_unnotified_script_keeps_delivery_record_but_not_expired_files(tmp_path, monkeypatch):
    from management_portal.society_service.script_runs import store, runtime
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    monkeypatch.setattr(runtime, 'RUN_ROOT', tmp_path)
    directory = tmp_path / 'script_run_delivery'
    directory.mkdir()
    now = datetime.now(timezone.utc)
    store.admit({'script_run_id': directory.name, 'status': 'succeeded', 'notified': False,
                 'started_at': (now-timedelta(days=9)).isoformat(), 'finished_at': (now-timedelta(days=8)).isoformat()})
    assert store.expire_artifacts(directory.name)
    run_directory_tasks(get_directory_cleanup_store())
    assert store.get(directory.name) is not None and not directory.exists()


def test_workbench_current_previous_replaced_deadline_and_shared_protection(tmp_path, monkeypatch):
    from management_portal.workbench import application_build as builder
    from management_portal.workbench.store import Store
    from management_common.directory.retention import RetentionStore
    from tests.support.projection_application_store_test_support import definition
    import hashlib
    monkeypatch.setattr(builder, '_artifact_root', lambda: tmp_path / 'builds')
    def build(application, actor):
        contents = {'example.html': application['commit'].encode()}
        index = {'entries': application['entries'], 'files': {'example.html': {
            'sha256': hashlib.sha256(contents['example.html']).hexdigest(),
            'size': len(contents['example.html']), 'content_type': builder.CONTENT_TYPES['.html']}}}
        digest = builder._store(index, contents)
        return {'status': 'ready', 'commit': application['commit'], 'artifact_hash': digest, **index}
    monkeypatch.setattr(builder, 'build_application', build)
    apps = Store()
    app_id, shared_id = 'workbench_123456789abc', 'workbench_abcdef012345'
    first = apps.create(app_id, definition(), 'alice')
    apps.create(shared_id, definition(), 'alice')
    hashes = [first['application_build']['artifact_hash']]
    for revision, commit in [(1, 'b'), (2, 'c'), (3, 'd')]:
        app = apps.update(app_id, {'application': {**first['application'], 'commit': commit*40}}, 'alice', revision)
        hashes.append(app['application_build']['artifact_hash'])
    retention = RetentionStore()
    retention.sweep(now=datetime.now(timezone.utc)+timedelta(days=8))
    run_directory_tasks(retention.queue)
    assert (tmp_path / 'builds' / hashes[0]).is_dir()  # shared app's current
    assert not (tmp_path / 'builds' / hashes[1]).exists()  # replaced > 7 days
    assert all((tmp_path / 'builds' / digest).is_dir() for digest in hashes[2:])
    apps.delete(shared_id, 'alice')
    run_directory_tasks(retention.queue)
    assert not (tmp_path / 'builds' / hashes[0]).exists()
    assert all((tmp_path / 'builds' / digest).is_dir() for digest in hashes[2:])
    apps.delete(app_id, 'alice')
    run_directory_tasks(retention.queue)
    assert not any((tmp_path / 'builds' / digest).exists() for digest in hashes)


def test_run_cleanup_retries_domain_failure_keeps_framework_resident(tmp_path, monkeypatch):
    from management_portal.features.test_framework import tau_fixtures
    from management_portal.features.test_framework.run_cleanup import finish_run
    run_id = 'testrun_0123456789abcdef'
    store = LifecycleStore()
    scope = store.open(str(tmp_path), actor='alice', run_id=run_id, case_id='case')
    fixed = 'resident_aaaaaaaaaaaa'
    store.bind(scope, fixed)
    with lifecycle_scope(scope, actor='alice'):
        record_allocation('resident_0123456789ab')
        record_allocation('workspace_0123456789ab')
    def fail(*args):
        raise RuntimeError('termination incomplete')
    monkeypatch.setattr(tau_fixtures, '_release_resource', fail)
    assert finish_run(run_id)['status'] == 'error'
    assert set(store.pending(scope)) == {'resident_0123456789ab', 'workspace_0123456789ab'}
    released = []
    monkeypatch.setattr(tau_fixtures, '_release_resource', lambda rid, key: released.append(rid))
    assert finish_run(run_id)['status'] == 'complete'
    assert set(released) == {'resident_0123456789ab', 'workspace_0123456789ab'}
    assert fixed not in released and store.scope(scope)['state'] == 'complete'


def test_maintenance_uses_existing_time_effect_runscript():
    from management_portal.workbench.integration.directory_maintenance import workflow_operations
    from management_portal.society_service.lineage.effect_script import parse
    operations = workflow_operations('/code/scripts/directory_retention.py')
    timer, effect, route = operations
    assert timer['value']['config']['event_type'] == 'time.reached'
    script = effect['value']['config']['script']
    parse(script)
    assert 'RunScript' in script and 'exclusive_key=directory-retention' in script
    assert route['value']['target'] == '$ref:retention_effect'


@pytest.mark.parametrize('operation', ['expire', 'delete'])
def test_test_report_index_survives_cleanup_transaction_failure(tmp_path, monkeypatch, operation):
    from contextlib import contextmanager
    from management_portal.features.test_framework.records import RunRecords
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    records = RunRecords(tmp_path / 'runs.json')
    run_id = records.create({}, 'alice')['run_id']
    records.update(run_id, {'status': 'passed', 'finished_at': '2020-01-01T00:00:00Z'})
    queue = get_directory_cleanup_store()
    transaction = queue.database.transaction
    @contextmanager
    def failed_commit(*args, **kwargs):
        with transaction(*args, **kwargs) as connection:
            yield connection
            raise RuntimeError('cleanup commit failed')
    monkeypatch.setattr(queue.database, 'transaction', failed_commit)
    with pytest.raises(RuntimeError, match='cleanup commit failed'):
        if operation == 'expire':
            records.expire(tmp_path / 'artifacts')
        else:
            records.delete_many([run_id], run_root=tmp_path / 'artifacts')
    assert records.get(run_id)['run_id'] == run_id
    assert not queue.status(owner_id=run_id)


def test_provider_release_reopen_and_host_account_protection(tmp_path, monkeypatch):
    from management_common.portal.paths import path as portal_path
    from management_common.directory.retention import RetentionStore
    from management_portal.execution.session.retention import released, reopened
    root = portal_path('provider-state') / 'dsh' / 'dsh_test-session'
    root.mkdir(parents=True)
    (root / 'transcript').write_text('test data')
    assert released('dsh', 'dsh_test-session') == [root]
    retention = RetentionStore()
    now = datetime.now(timezone.utc)
    assert retention.sweep(now=now+timedelta(days=29))['queued'] == 0
    reopened('dsh', 'dsh_test-session')
    assert retention.sweep(now=now+timedelta(days=31))['queued'] == 0
    released('dsh', 'dsh_test-session')
    assert retention.sweep(now=now+timedelta(days=31))['queued'] == 1
    run_directory_tasks(retention.queue)
    assert not root.exists()
    host = tmp_path / 'account'
    transcript = host / 'projects' / 'project' / 'session.jsonl'
    transcript.parent.mkdir(parents=True)
    transcript.write_text('adopted')
    assert released('claude', 'session', config_dir=str(host)) == []
    assert released('claude', '*', config_dir=str(host)) == []
    assert transcript.exists()
    # Account provenance wins even if a host chose a home under an instance area.
    from management_portal.execution.accounts import registrations as account_registrations
    root.mkdir(parents=True)
    monkeypatch.setattr(account_registrations, 'registrations', lambda: [{'config': {'account_dir': str(root)}}])
    assert released('dsh', 'dsh_test-session') == []


def test_runtime_temporary_directory_is_owned_and_cleanup_retry_is_durable(monkeypatch):
    from management_common.file.retention import temporary_directory, recover_temporary_directories
    from management_common.directory import cleanup_store as cleanup
    from management_common.owned_path_deletion import OwnedPathDeletionStore
    from pathlib import Path
    queue = cleanup.get_directory_cleanup_store()
    remove = OwnedPathDeletionStore.remove
    monkeypatch.setattr(OwnedPathDeletionStore, 'remove', lambda *a, **kw: (_ for _ in ()).throw(PermissionError('occupied')))
    with temporary_directory(prefix='retention-test-') as temporary:
        path = Path(temporary)
        (path / 'data').write_text('runtime')
    assert path.exists() and queue.pending_at(path)
    monkeypatch.setattr(OwnedPathDeletionStore, 'remove', remove)
    with queue.database.transaction() as connection:
        connection.execute(f"""UPDATE {queue.tasks} SET next_attempt_at=clock_timestamp() WHERE task_id IN (SELECT cleanup_id FROM {queue.rows})""")
    recover_temporary_directories()
    assert not path.exists()


def test_effect_recovery_is_immediate_and_output_seven_days(tmp_path):
    from management_portal.society_service.graph.artifacts import ArtifactStore
    from management_common.directory.retention import RetentionStore
    artifacts = ArtifactStore(tmp_path / 'effects')
    recovery = artifacts.put('lineage_a', 'activation', {'resume': True}, purpose='recovery')
    output = artifacts.put('lineage_a', 'activation', {'answer': True}, purpose='output')
    artifacts.clear_recovery('lineage_a', 'activation')
    with pytest.raises(FileNotFoundError):
        artifacts.read('lineage_a', 'activation', recovery)
    assert artifacts.read('lineage_a', 'activation', output) == {'answer': True}
    retention = RetentionStore()
    retention.sweep(now=datetime.now(timezone.utc)+timedelta(days=8))
    run_directory_tasks(retention.queue)
    with pytest.raises(FileNotFoundError):
        artifacts.read('lineage_a', 'activation', output)


def test_script_run_inherits_scope_and_is_stopped_and_deleted_at_run_end(tmp_path, monkeypatch):
    from management_portal.society_service.script_runs import service, store as scripts, runtime
    from management_portal.features.test_framework.run_cleanup import finish_run
    run_id = 'testrun_0123456789abcdef'
    scope_store = LifecycleStore()
    scope = scope_store.open(str(tmp_path), actor='alice', run_id=run_id, case_id='case')
    script = tmp_path / 'fixture.py'
    script.write_text('print("never executed")')
    monkeypatch.setattr(runtime, 'RUN_ROOT', tmp_path / 'scripts')
    monkeypatch.setattr(service, 'owning_lineage', lambda *args: 'lineage_0123456789ab')
    from management_portal.society_service.lineage import aggregate as lineage_aggregate
    from types import SimpleNamespace
    monkeypatch.setattr(lineage_aggregate, 'lineage_catalog_store',
                        lambda: SimpleNamespace(get=lambda identifier: {'lineage_id': identifier}))
    monkeypatch.setattr(service, 'launch', lambda *args: None)
    with lifecycle_scope(scope, actor='alice'):
        receipt = service.start({'path': str(script), 'cwd': str(tmp_path), 'runtime': 'python'}, 'alice')
    identifier = receipt['script_run_id']
    assert scope_store.pending(scope) == [identifier]
    assert scripts.get(identifier)['identity']['test_run_id'] == run_id
    directory = runtime.RUN_ROOT / identifier
    directory.mkdir(parents=True)
    (directory / 'output').write_text('fixture')
    stopped = []
    def stop(identifier, caller, **kwargs):
        stopped.append(identifier)
        with scripts.edit(identifier) as record:
            record.update(status='cancelled', finished_at=datetime.now(timezone.utc).isoformat())
    monkeypatch.setattr(service, 'cancel', stop)
    assert finish_run(run_id)['status'] == 'complete'
    assert stopped == [identifier] and scripts.get(identifier) is None and not directory.exists()


def test_script_rpc_carries_scope_without_a_database_connection(monkeypatch):
    import io
    from management_portal.society_service.script_runs import runner
    requests = []
    def request(value, **kwargs):
        requests.append(value)
        return io.BytesIO(b'{"ok":true}')
    monkeypatch.setattr(runner.urllib.request, 'urlopen', request)
    assert runner.http_forward({'token': 'fixture', 'portal_url': 'http://fixture.invalid',
                                'resource_lifecycle_id': 'scope'} )({'instruction': 'CreateWorkspace'}) == {'ok': True}
    assert requests[0].get_header('X-portal-resource-lifecycle') == 'scope'


def test_upload_writer_hooks_capture_run_and_transfer_directory_ownership(tmp_path):
    from management_common.upload import retention as upload_retention
    from management_common.directory.retention import RetentionStore
    scope_store = LifecycleStore()
    scope = scope_store.open(str(tmp_path), actor='alice', run_id='testrun_0123456789abcdef', case_id='case')
    directory = tmp_path / 'upload'
    directory.mkdir()
    with lifecycle_scope(scope, actor='alice'):
        upload_retention.created(directory, upload_id='upload_'+'a'*24, created_at=datetime.now(timezone.utc).isoformat())
    assert scope_store.pending(scope) == ['upload_'+'a'*24]
    upload_retention.consumed(directory, owner_id='message_1')
    retention = RetentionStore()
    assert retention.sweep(now=datetime.now(timezone.utc)+timedelta(days=8))['queued'] == 0
    assert upload_retention.deleted(directory)
    run_directory_tasks(retention.queue)
    assert not directory.exists()


def test_mechanical_maintenance_reports_pending_failure_and_retries(tmp_path, monkeypatch):
    from management_portal.workbench.integration.directory_maintenance import run
    from management_common.directory.retention import RetentionStore
    from management_common.directory import cleanup_store as cleanup
    now = datetime.now(timezone.utc)
    path = tmp_path / 'background'
    path.mkdir()
    retention = RetentionStore()
    retention.declare(path, category='background', owner_id='task', finished_at=now-timedelta(days=8))
    remove = cleanup.remove_path
    monkeypatch.setattr(cleanup, 'remove_path', lambda path: (_ for _ in ()).throw(PermissionError('occupied')))
    first = run(now=now, test_roots=[])
    assert first['queued'] == 1 and first['ok']
    assert retention.queue.advance_owner('task')[0]['status'] == 'retry'
    first = run(now=now, test_roots=[])
    assert not first['ok']
    assert first['pending_cleanup'][0]['last_error'] == 'occupied' and path.exists()
    monkeypatch.setattr(cleanup, 'remove_path', remove)
    with retention.queue.database.transaction() as connection:
        connection.execute(f"""UPDATE {retention.queue.tasks} SET next_attempt_at=clock_timestamp() WHERE task_id IN (SELECT cleanup_id FROM {retention.queue.rows})""")
    retention.queue.advance_owner('task')
    second = run(now=now, test_roots=[])
    assert second['ok'] and not second['pending_cleanup'] and not path.exists()


@pytest.mark.parametrize('waiting', ['batch_limit', 'not_due'])
def test_mechanical_maintenance_keeps_normal_waiting_work_without_failure(tmp_path, waiting):
    """A bounded pass is successful with unattempted work; it must stay queued."""
    from management_portal.workbench.integration.directory_maintenance import run
    from management_common.directory.retention import RetentionStore
    retention = RetentionStore()
    count = 101 if waiting == 'batch_limit' else 1
    for number in range(count):
        path = tmp_path / f'waiting-{number}'
        path.mkdir()
        with retention.queue.database.transaction() as connection:
            retention.queue.enqueue(path, owner_id=f'waiting-{number}',
                                    operation_id=f'waiting-{number}', actor='test-actor',
                                    connection=connection)
    if waiting == 'not_due':
        with retention.queue.database.transaction() as connection:
            connection.execute(f"""UPDATE {retention.queue.tasks} SET next_attempt_at=clock_timestamp()+interval '1 hour' WHERE task_id IN (SELECT cleanup_id FROM {retention.queue.rows})""")
    result = run(test_roots=[])
    assert result['ok'], result['errors']
    assert len(result['pending_cleanup']) == count
    assert result['pending_cleanup'][0]['status'] == 'pending'
    assert not result['pending_cleanup'][0]['last_error']
    assert result['cleanup'] == []
    assert sum(path.exists() for path in tmp_path.glob('waiting-*')) == count


def test_mechanical_maintenance_leaves_projection_release_to_its_leased_owner(monkeypatch):
    from management_portal.workbench.integration.directory_maintenance import run
    from management_portal.workbench.resource_lifecycle import ResourceProjectionCleanup
    monkeypatch.setattr(ResourceProjectionCleanup, 'pending', lambda self: pytest.fail("unexpected outbox scan"))
    result = run(test_roots=[])
    assert result['ok'] and 'pending_projections' not in result


def test_cache_eviction_blocks_replacement_until_published_file_is_removed(tmp_path):
    from management_portal.runtime import status_cache_store
    from management_common.directory.retention import RetentionStore
    path = tmp_path / 'cache.json'
    status_cache_store.write(path, {'disk_status:1': {'payload': 'first'}})
    retention = RetentionStore()
    assert retention.sweep(cache_capacities={'status': 0})['queued'] == 1
    status_cache_store.write(path, {'disk_status:1': {'payload': 'second'}})
    assert status_cache_store.read(path) == {'disk_status:1': {'payload': 'first'}}
    run_directory_tasks(retention.queue)
    assert status_cache_store.read(path) == {}
    status_cache_store.write(path, {'disk_status:1': {'payload': 'third'}})
    assert status_cache_store.read(path)['disk_status:1']['payload'] == 'third'


def test_active_cache_builder_is_not_evicted_and_does_not_block_other_cleanup(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from management_common.file.retention import cache_file
    from management_common.directory.retention import RetentionStore
    active, idle = tmp_path / 'active', tmp_path / 'idle'
    for path in (active, idle):
        with cache_file(path, group='article'):
            path.write_bytes(b'content')
    ready, finish = Event(), Event()
    def build():
        with cache_file(active, group='article'):
            ready.set()
            assert finish.wait(5)
    retention = RetentionStore()
    with ThreadPoolExecutor() as executor:
        future = executor.submit(build)
        assert ready.wait(5)
        try:
            assert retention.sweep(cache_capacities={'article': 0})['queued'] == 1
            run_directory_tasks(retention.queue)
            assert active.exists() and not idle.exists()
        finally:
            finish.set()
        future.result()
    assert retention.sweep(cache_capacities={'article': 0})['queued'] == 1
    run_directory_tasks(retention.queue)
    assert not active.exists()


def test_fixed_artifact_uses_relative_scope_for_declaration_and_index(isolated_portal_case):
    from management_common.directory import dependencies as deps
    from management_common.directory.retention import RetentionStore
    from management_common.instance.manifest import current_instance
    from management_common.portal.database import portal_database

    with isolated_portal_case():
        path = current_instance().directory('cache') / 'test-render' / 'draft.pdf'
        store = RetentionStore()
        with portal_database(schema='directory_lifecycle').transaction() as connection:
            deps.initialize(connection)
        store.declare(path, category='cache', owner_id='test-article')
        with store.database.read() as connection:
            row = connection.execute(f'SELECT location FROM {store.table} WHERE owner_id=%s', ('test-article',)).fetchone()
            assert row['location'] == 'cache:test-render/draft.pdf'
            row = connection.execute(f'SELECT object_id,location,path_key FROM {deps.schema()}.directory_dependencies '
                                     'WHERE owner_id=%s', ('test-article',)).fetchone()
            assert {row['object_id'], row['location'], row['path_key']} == {'cache:test-render/draft.pdf'}
