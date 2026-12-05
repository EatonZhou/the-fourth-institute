"""Feature entry points keep lifecycle leases and durable end-of-work cleanup.

:design: decision_4aa13bc21e8e
:profiles: local.fixture
:risk: no-external-side-effects

:module: platform.core
"""
from tests.support.directory_task_support import run_directory_tasks
from datetime import timedelta
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

from tests.support.runtime_configuration_support import child_database_environment

import pytest

from management_common.database.time import instant
from management_common.directory.retention import RetentionStore
from management_common.resource.lifecycle import LifecycleStore, current_lifecycle, lifecycle_scope
from management_common.tasks.attempts import attempt_scope
from management_common.process import observation; from management_common.tasks import business_tasks; from management_portal.features.paper import collection_jobs as jobs, state_store as paper_state_store
from management_portal.features.paper import job_records
from tests.support.retention_consumers_test_support import artifact


def test_deep_read_real_thread_holds_test_lease_and_tracks_files(tmp_path, monkeypatch):
    from management_portal.features.paper import reading_jobs as reading
    from management_common.resource.identity import get_resource_type_registry
    from management_portal.features.test_framework.run_cleanup import finish_run
    store = LifecycleStore()
    run_id = 'testrun_feature_reading'
    scope = store.open(str(tmp_path), actor='alice', run_id=run_id, case_id='deep-read')
    entered, release, done = Event(), Event(), Event()
    seen = []
    path = tmp_path / 'reading-work'
    job = {'job_id': 'deep-read-feature', 'status': 'queued', 'created_by': 'alice'}
    with lifecycle_scope(scope, actor='alice'):
        paper_state_store.append('deep_read_jobs', job)
    monkeypatch.setattr(reading, '_latest_deep_read_job', lambda **kw: job)

    def work(job_id):
        try:
            path.mkdir()
            (path / 'trace').write_text('isolated background output')
            RetentionStore().declare(path, category='background', owner_id=job_id)
            seen.append((current_lifecycle(), get_resource_type_registry().new_id('paper')))
            entered.set()
            assert release.wait(10)
        finally:
            done.set()

    monkeypatch.setattr(reading, '_run_deep_read_job', work)
    from management_portal.features.paper import task_queue
    from management_common.tasks import store as business_tasks_store
    from management_common.tasks import runtime as business_tasks_runtime
    monkeypatch.setattr(business_tasks_runtime, "_HANDLERS", {})
    business_tasks_store.install()
    task_queue.register_handlers()
    with business_tasks_store.database().read() as db:
        task = business_tasks_store.read_task(db, 'paper-deep-read', job['job_id'])
    assert task['actor'] == 'alice' and task['payload']['lifecycle_id'] == scope
    payload = task['payload']
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(business_tasks_runtime._HANDLERS["paper-deep-read"][0], job["job_id"], payload)
        try:
            assert entered.wait(5)
            assert seen[0][0] == scope
            assert artifact(path)['test_run_id'] == run_id
            assert store.pending(scope) == [seen[0][1]]
            with pytest.raises(TimeoutError, match='active requests'):
                store.seal(scope, timeout=0.1)
            assert len(seen) == 1
        finally:
            release.set()
            future.result(timeout=5)
    assert done.wait(5)
    store.seal(scope, timeout=5)
    for identifier in store.pending(scope):
        store.released(scope, identifier)  # Allocated identity only; no Paper object exists.
    finish_run(run_id)
    assert not path.exists()


@pytest.mark.parametrize('conversion_fails', [False, True])
def test_presentation_occupied_work_is_durable_and_retryable(tmp_path, monkeypatch, conversion_fails):
    import os
    from management_portal.resources import office_preview as preview
    from management_common.directory.cleanup_store import DirectoryCleanupStore
    monkeypatch.setattr(preview, 'instance_runtime_root', lambda: tmp_path)
    monkeypatch.setattr(preview, 'libreoffice', lambda: 'fixture-soffice')
    work = []
    declared = []
    def convert(command, **options):
        directory = Path(options['cwd'])
        work.append(directory)
        retention = RetentionStore()
        with retention.database.read() as connection:
            declared.extend(connection.execute(f'SELECT category FROM {retention.table}').fetchall())
        (directory / 'document.pdf').write_bytes(b'%PDF-fixture')
        return SimpleNamespace(returncode=1 if conversion_fails else 0)
    monkeypatch.setattr(preview, 'run_process', convert)
    real_unlink = os.unlink
    def occupied(path, *args, **kwargs):
        if Path(path).name == 'document.pptx':
            raise PermissionError('fixture: occupied conversion directory')
        return real_unlink(path, *args, **kwargs)
    with monkeypatch.context() as failure:
        failure.setattr(os, 'unlink', occupied)
        if conversion_fails:
            with pytest.raises(preview.OfficePreviewError, match='损坏'):
                preview.office_pdf(b'fixture', 'document.pptx')
        else:
            pdf = preview.office_pdf(b'fixture', 'document.pptx')
            assert pdf.read_bytes().startswith(b'%PDF-')
        assert any(row['category'] == 'runtime_tmp' for row in declared)
        queue = DirectoryCleanupStore()
        receipts = queue.status()
        assert len(receipts) == 1 and receipts[0]['status'] == 'retry'
        assert 'occupied conversion directory' in receipts[0]['last_error']
        assert list(tmp_path.rglob('document.pptx'))
    # Reopen the durable queue and invoke its allocation owner, as maintenance
    # does. Reserved cleanup retains its inode claim until that owner retries.
    from management_common.file.retention import recover_temporary_directories
    queue = DirectoryCleanupStore()
    with queue.database.transaction() as connection:
        connection.execute(f"""UPDATE {queue.tasks} SET next_attempt_at=clock_timestamp() WHERE task_id IN (SELECT cleanup_id FROM {queue.rows})""")
    assert not recover_temporary_directories()['errors']
    assert queue.status()[0]['status'] == 'completed'
    assert not work[0].exists()
    assert not list(tmp_path.rglob('document.pptx'))


def _claim_collector(job, *, expired=False):
    with paper_state_store.database().transaction() as connection:
        attempt = job_records.claim_now(connection, 'paper-collection', job['job_id'], 90, expired=expired)
    assert attempt is not None
    return attempt


def _without_terminal_clock(job_id):
    # The migration preserves historical unknown terminal clocks as epoch.
    with paper_state_store.database().transaction() as connection:
        connection.execute(f"UPDATE {job_records.tasks()} SET ended_at=%s WHERE kind='paper-collection' AND task_id=%s",
                           (instant(0), job_id))


def _collector_input(job):
    from management_portal.features.paper.collector import CONTRACT
    return paper_state_store.merge('collector_jobs', job['job_id'], {
        'collector_contract': CONTRACT, 'direction': 'fixture', 'max_papers': 1,
        'requested_message_id': 'msg_fixture',
    })


def _collector_task(job_id):
    from management_common.tasks.store import read_task
    with paper_state_store.database().read() as conn:
        return read_task(conn, 'paper-collection', job_id)


def _hide_historical_collector(job_id):
    """Represent a cut-over deleted collector retaining its original task and writer."""
    from management_common.state import deletions
    with paper_state_store.locked('collector_jobs') as conn:
        assert deletions.record(conn, 'paper-collection', job_id, cause='delete:'+job_id, deleted_by='alice')
        assert conn.execute('DELETE FROM collector_jobs WHERE job_id=%s', (job_id,)).rowcount == 1


@pytest.fixture
def collection(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, '_notify_paper_projection', lambda *a, **kw: None)
    monkeypatch.setattr(jobs, 'PAPER_COLLECTOR_WORK_ROOT', tmp_path)
    def create(*, status='running', owner=None, updated_at=100, deleted=False):
        job_id = 'collector-retention'
        job = {'job_id': job_id, 'status': 'cancelled' if deleted else status, 'created_by': 'alice',
               'created_at': 1, 'updated_at': updated_at,
               'process_owner': owner or {}}
        paper_state_store.append('collector_jobs', job)
        if deleted:
            _hide_historical_collector(job_id)
        if updated_at is None and job['status'] in jobs._TERMINAL_STATUSES:
            _without_terminal_clock(job_id)
        path = tmp_path / job_id
        path.mkdir()
        (path / 'stdout.json').write_text('fixture')
        RetentionStore().declare(path, category='background', owner_id=job_id, created_at=instant(1))
        return job, path
    return create


@pytest.mark.parametrize('transition', ['stale', 'error', 'done', 'cancelled', 'delete'])
def test_collector_terminal_entry_persists_deadline_atomically(collection, monkeypatch, transition):
    job, path = collection()
    monkeypatch.setattr(jobs, '_now', lambda: 200000)
    if transition == 'stale':
        jobs.expire_task(job['job_id'], {}, 'deadline')
        assert jobs.list_paper_collection_jobs()['jobs'][0]['status'] == 'error'
    elif transition == 'delete':
        jobs.delete_paper_collection_job({'job_id': job['job_id']})
        attempt = _claim_collector(job)
        with attempt_scope(attempt):
            jobs.cancel_task(job['job_id'], attempt['payload'])
    else:
        jobs._set_paper_collection_job(job['job_id'], {'status': transition})
    ended_at = _collector_task(job['job_id'])['ended_at'] if transition == 'delete' else instant(200000)
    assert artifact(path)['eligible_at'] == ended_at + timedelta(days=7)
    retention = RetentionStore()
    assert retention.sweep(now=ended_at + timedelta(days=7, seconds=-1))['queued'] == 0
    assert path.exists()
    assert retention.sweep(now=ended_at + timedelta(days=7))['queued'] == 1
    run_directory_tasks(retention.queue)
    assert not path.exists()


def test_retention_failure_rolls_back_terminal_transition(collection, monkeypatch):
    job, path = collection()
    _claim_collector(job)
    def fail(*args, **kwargs):
        raise RuntimeError('fixture retention unavailable')
    monkeypatch.setattr(RetentionStore, 'finish', fail)
    with pytest.raises(RuntimeError, match='retention unavailable'):
        jobs._set_paper_collection_job(job['job_id'], {'status': 'error'})
    assert paper_state_store.get('collector_jobs', job['job_id'])['status'] == 'running'
    assert artifact(path)['eligible_at'] is None


@pytest.mark.parametrize('status', ['done', 'error', 'cancelled', 'deleted'])
def test_terminal_read_reconciles_missing_deadline_without_mtime(collection, monkeypatch, status):
    import os
    job, path = collection(status=status, updated_at=200000, deleted=status == 'deleted')
    os.utime(path, (1, 1))
    monkeypatch.setattr(jobs, '_now', lambda: 900000)
    jobs.reconcile_collection_retention()
    assert artifact(path)['eligible_at'] == instant(200000) + timedelta(days=7)
    jobs.reconcile_collection_retention()
    assert _collector_task(job['job_id'])['ended_at'] == instant(200000)
    assert artifact(path)['eligible_at'] == instant(200000) + timedelta(days=7)


def test_delete_preserves_live_collector_until_writer_finishes(collection, monkeypatch):
    job, path = collection()
    attempt = _claim_collector(job)
    jobs.delete_paper_collection_job({'job_id': job['job_id']})
    jobs.reconcile_collection_retention()
    retention = RetentionStore()
    assert artifact(path)['eligible_at'] is None
    assert retention.sweep(now=instant(9000000000))['queued'] == 0
    assert path.exists()
    monkeypatch.setattr(jobs, '_now', lambda: 300000)
    with attempt_scope(attempt):
        jobs.cancel_task(job['job_id'], attempt['payload'])
    jobs._finish_paper_collection_job(job['job_id'])
    ended = _collector_task(job['job_id'])['ended_at']
    assert artifact(path)['eligible_at'] == ended + timedelta(days=7)
    state = paper_state_store.get('collector_jobs', job['job_id'])
    assert state is None and _collector_task(job['job_id'])['state'] == 'cancelled'
    monkeypatch.setattr(jobs, '_now', lambda: 400000)
    jobs._finish_paper_collection_job(job['job_id'])
    assert artifact(path)['eligible_at'] == ended + timedelta(days=7)
    assert _collector_task(job['job_id'])['ended_at'] == ended


def test_terminal_missing_file_is_not_expiry(collection):
    job, path = collection(status='done', updated_at=200000)
    (path / 'stdout.json').unlink()
    path.rmdir()
    jobs.reconcile_collection_retention()
    assert artifact(path)['eligible_at'] == instant(200000) + timedelta(days=7)
    assert RetentionStore().queue.status(owner_id=job['job_id']) == []


def test_maintenance_reconciles_hidden_terminal_writer_without_list_read(collection):
    from management_portal.workbench.integration import directory_maintenance
    job, path = collection(status='deleted', deleted=True, updated_at=200000)
    report = directory_maintenance.run(test_roots=[], now=instant(200001))
    assert report['paper_collections'] == {'checked': 1, 'errors': []}
    assert report['paper_figures']['errors'] == []
    assert artifact(path)['eligible_at'] == instant(200000) + timedelta(days=7)
    assert path.exists()


def test_maintenance_keeps_unfinished_and_unobservable_writers(collection):
    job, path = collection(status='running', updated_at=1)
    _claim_collector(job)
    result = jobs.reconcile_collection_retention()
    assert result == {'checked': 0, 'errors': []}
    assert artifact(path)['eligible_at'] is None
    paper_state_store.merge('collector_jobs', job['job_id'], {
        'status': 'cancelled', 'process_owner': {'host': 'unobservable-fixture-host'},
    })
    _hide_historical_collector(job['job_id'])
    assert jobs.reconcile_collection_retention() == {'checked': 1, 'errors': []}
    assert artifact(path)['eligible_at'] is None


def test_maintenance_isolates_unknown_terminal_clock(collection):
    job, path = collection(status='done', updated_at=200000)
    paper_state_store.append('collector_jobs', {
        'job_id': 'collector-unknown-clock', 'status': 'cancelled',
        'process_owner': {},
    })
    RetentionStore().declare(path.parent / 'unknown', category='background', owner_id='collector-unknown-clock')
    _without_terminal_clock('collector-unknown-clock')
    _hide_historical_collector('collector-unknown-clock')
    result = jobs.reconcile_collection_retention()
    assert result['checked'] == 1
    assert len(result['errors']) == 1 and 'collector-unknown-clock' in result['errors'][0]
    assert artifact(path)['eligible_at'] == instant(200000) + timedelta(days=7)


def test_dead_process_terminal_reconciliation_persists_observed_end(collection, monkeypatch):
    import json
    import subprocess
    import sys
    result = subprocess.run([sys.executable, '-c',
        'import json, os; from management_common.process.observation import process_identity; print(json.dumps(process_identity()), flush=True); os._exit(0)'],
        check=True, capture_output=True, text=True)
    owner = json.loads(result.stdout)
    assert not observation.process_is_alive(owner)
    job, path = collection(status='deleted', deleted=True, owner=owner)
    monkeypatch.setattr(jobs, '_now', lambda: 400000)
    jobs.reconcile_collection_retention()
    assert artifact(path)['eligible_at'] == instant(400000) + timedelta(days=7)
    current = _collector_task(job['job_id'])
    assert current['result_ref']['collector_process_owner'] == {} and current['ended_at'] == instant(400000)
    monkeypatch.setattr(jobs, '_now', lambda: 500000)
    jobs.reconcile_collection_retention()
    assert artifact(path)['eligible_at'] == instant(400000) + timedelta(days=7)


def test_collector_process_exit_skips_finally_then_stale_owner_finishes(collection, monkeypatch):
    import subprocess
    import sys
    job, path = collection()
    _collector_input(job)
    program = r"""
from tests.support.runtime_configuration_support import bind_child_database
bind_child_database()
import os, sys
from pathlib import Path
from management_common.process import observation; from management_portal.features.paper import collection_jobs as jobs; from management_portal.features.paper import collector as paper_collector; from management_portal.features.paper import projection as paper_projection
job_id, work_root = sys.argv[1:]
jobs.PAPER_COLLECTOR_WORK_ROOT = Path(work_root)
jobs._notify_paper_projection = lambda *a, **k: None
jobs.resource_index_papers = lambda **k: []
jobs._set_paper_collection_job(job_id, {'process_owner': observation.process_identity()})
def crash(**options):
    (Path(work_root) / job_id / 'interrupted.marker').write_text('writer reached turn')
    os._exit(17)
paper_projection.turn = crash
with paper_collector.authenticated_request({'type': 'human', 'id': 'alice'}):
    jobs._run_paper_collection_job(job_id)
"""
    result = subprocess.run([sys.executable, '-c', program, job['job_id'], str(path.parent)],
                            env=child_database_environment(), capture_output=True, text=True, timeout=15)
    assert result.returncode == 17, result.stderr
    assert (path / 'interrupted.marker').read_text() == 'writer reached turn'
    current = paper_state_store.get('collector_jobs', job['job_id'])
    assert current['status'] == 'running'
    assert not observation.process_is_alive(current['process_owner'])
    assert artifact(path)['eligible_at'] is None
    # Move only this attempt past its canonical lease and task deadline.
    with paper_state_store.database().transaction() as connection:
        connection.execute(f"""UPDATE {job_records.tasks()} SET
            lease_until=clock_timestamp()-interval '1 second',
            deadline_at=clock_timestamp()-interval '1 second'
            WHERE kind='paper-collection' AND task_id=%s""", (job['job_id'],))
    attempt = _claim_collector(job, expired=True)
    assert attempt['attempts'] == 2
    confirmed_at = current['updated_at'] + 91
    monkeypatch.setattr(jobs, '_now', lambda: confirmed_at)
    with attempt_scope(attempt):
        jobs.expire_task(job['job_id'], attempt['payload'], 'deadline')
    assert jobs.list_paper_collection_jobs()['jobs'][0]['status'] == 'error'
    assert artifact(path)['eligible_at'] == instant(confirmed_at) + timedelta(days=7)


def test_terminal_without_time_requires_owner_confirmation(collection):
    job, path = collection(status='done', updated_at=None)
    assert 'no confirmed terminal time' in jobs.reconcile_collection_retention()['errors'][0]
    assert artifact(path)['eligible_at'] is None
    assert RetentionStore().queue.status(owner_id=job['job_id']) == []


def test_explicit_writer_confirmation_supplies_missing_terminal_clock(collection, monkeypatch):
    job, path = collection(status='done', updated_at=None)
    monkeypatch.setattr(jobs, '_now', lambda: 500000)
    jobs._finish_paper_collection_job(job['job_id'])
    assert artifact(path)['eligible_at'] == instant(500000) + timedelta(days=7)
    assert paper_state_store.get('collector_jobs', job['job_id'])['updated_at'] == 500000


def test_unknown_remote_writer_is_not_expired(collection):
    job, path = collection(status='deleted', deleted=True, owner={'host': 'unobservable-fixture-host'})
    jobs.reconcile_collection_retention()
    assert artifact(path)['eligible_at'] is None
    assert RetentionStore().sweep(now=instant(9000000000))['queued'] == 0
    assert path.exists()


def test_real_collector_deleted_during_turn_finishes_only_after_last_file_write(collection, monkeypatch):
    from management_portal.features.paper import projection as paper_projection
    job, path = collection()
    job = _collector_input(job)
    entered, release = Event(), Event()
    monkeypatch.setattr(jobs, 'resource_index_papers', lambda **kw: [])
    def turn(**options):
        entered.set()
        assert release.wait(5)
        assert options['cancellation_requested']()
        raise RuntimeError('fixture turn stopped after deletion')
    monkeypatch.setattr(paper_projection, 'turn', turn)
    pool = ThreadPoolExecutor(1)
    try:
        future = pool.submit(jobs.run_task, job["job_id"], {"actor": "alice"})
        assert entered.wait(5)
        jobs.delete_paper_collection_job({'job_id': job['job_id']})
        jobs._set_paper_collection_job(job['job_id'], {'status': 'running', 'step': 'late progress'})
        state = paper_state_store.get('collector_jobs', job['job_id'])
        assert state is None and _collector_task(job['job_id'])['state'] == 'running'
        assert artifact(path)['eligible_at'] is None
        assert RetentionStore().sweep(now=instant(9000000000))['queued'] == 0
        monkeypatch.setattr(jobs, '_now', lambda: 600000)
    finally:
        release.set()
        with pytest.raises(RuntimeError, match="after deletion"):
            future.result(timeout=5)
        pool.shutdown()
    assert (path / 'stderr.log').read_text() == 'fixture turn stopped after deletion'
    assert artifact(path)['eligible_at'] is None
    attempt = _claim_collector(job)
    assert attempt['cancel_requested_at'] is not None
    with attempt_scope(attempt):
        jobs.cancel_task(job['job_id'], attempt['payload'])
    assert artifact(path)['eligible_at'] == _collector_task(job['job_id'])['ended_at'] + timedelta(days=7)
    state = paper_state_store.get('collector_jobs', job['job_id'])
    assert state is None and _collector_task(job['job_id'])['state'] == 'cancelled'


def test_expiry_releases_unclaimed_collector_work(collection, monkeypatch):
    job, path = collection(status="queued")
    monkeypatch.setattr(jobs, "_now", lambda: 700000)
    jobs.expire_task(job["job_id"], {}, "deadline")
    assert artifact(path)["eligible_at"] == instant(700000) + timedelta(days=7)
    assert paper_state_store.get("collector_jobs", job["job_id"])["status"] == "error"


def test_terminal_write_failure_does_not_expire_running_collector(collection, monkeypatch):
    from management_portal.features.paper import projection as paper_projection
    job, path = collection()
    _collector_input(job)
    monkeypatch.setattr(jobs, 'resource_index_papers', lambda **k: [])
    original = jobs._set_paper_collection_job
    def set_job(identifier, patch):
        if patch.get('status') == 'error':
            raise RuntimeError('terminal write unavailable')
        return original(identifier, patch)
    monkeypatch.setattr(jobs, '_set_paper_collection_job', set_job)
    monkeypatch.setattr(jobs, '_now', lambda: 800000)
    def turn(**kw):
        raise RuntimeError('business failed')
    monkeypatch.setattr(paper_projection, 'turn', turn)
    attempt = _claim_collector(job)
    with attempt_scope(attempt):
        with pytest.raises(RuntimeError, match='terminal write unavailable'):
            jobs.run_task(job['job_id'], attempt['payload'])
    current = paper_state_store.get('collector_jobs', job['job_id'])
    row = artifact(path)
    assert current['status'] == 'running'
    assert row['eligible_at'] is None, 'nonterminal job received durable expiry'


@pytest.mark.parametrize('defect', ['missing_fields', 'running_without_receipt', 'actor_mismatch'])
def test_collection_fixture_does_not_bypass_current_input_guard(collection, monkeypatch, defect):
    from management_portal.features.paper import collector as paper_collector
    job, path = collection()
    if defect != 'missing_fields':
        job = paper_state_store.merge('collector_jobs', job['job_id'], {
            'direction': 'fixture', 'max_papers': 1, 'requested_message_id': 'msg_fixture'})
    if defect == 'actor_mismatch':
        job = paper_state_store.merge('collector_jobs', job['job_id'], {'status': 'queued'})
    def forbidden(*args, **kwargs):
        pytest.fail('Unsafe collection input must not start or resubmit work')
    monkeypatch.setattr(business_tasks, 'start', forbidden)
    actor = 'bob' if defect == 'actor_mismatch' else 'alice'
    if defect == 'running_without_receipt':
        first = _claim_collector(job)
        with paper_state_store.database().transaction() as connection:
            job_records.release(connection, first)
        retry = _claim_collector(job)
        assert retry['attempts'] == 2
        monkeypatch.setattr(paper_collector.paper_projection, 'turn', forbidden)
        with attempt_scope(retry):
            jobs.run_task(job["job_id"], retry['payload'])
    else:
        jobs.run_task(job["job_id"], {"actor": actor})
    assert paper_state_store.get("collector_jobs", job["job_id"])["status"] == "error"
    assert artifact(path)["eligible_at"] is not None
