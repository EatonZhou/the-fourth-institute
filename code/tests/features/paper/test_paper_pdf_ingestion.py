"""PDF bytes are checked before publication, without changing Creation semantics.

:design: decision_528bf9985705


:module: workflow.paper
"""
import io
from unittest import mock

import pytest

from management_portal.features.paper import registration as paper_registration, store as paper_store
from management_portal.resources.registration import ResourceRegistrationStore
from tests.support.paper_entry_idempotency_test_support import intents


@pytest.fixture
def store(tmp_path, monkeypatch):
    result = paper_store.PaperStore(tmp_path / 'papers')
    result.ensure()
    monkeypatch.setattr(paper_store, 'ALLOWED_FILE_ROOTS', [tmp_path])
    monkeypatch.setattr(paper_store, 'PAPER_STORE', result)
    monkeypatch.setattr(paper_registration, 'PAPER_STORE', result)
    monkeypatch.setattr(paper_store.time, 'sleep', lambda _: None)
    return result


@pytest.mark.parametrize('entry', ['public', 'store'])
@pytest.mark.parametrize('data', [b'<!DOCTYPE html><title>Sign in</title>', b''])
def test_invalid_local_pdf_is_rejected_before_creation(store, tmp_path, entry, data):
    source = tmp_path / 'input.pdf'
    source.write_bytes(data)
    callback = paper_registration.register_paper if entry == 'public' else store.register
    with (
        mock.patch.object(ResourceRegistrationStore, 'reserve', wraps=ResourceRegistrationStore().reserve) as reserve,
        mock.patch.object(paper_registration, '_start_summary_task') as summary,
        mock.patch.object(paper_registration, '_start_assets_task') as assets,
        mock.patch.object(paper_registration, 'get_paper_detail', side_effect=lambda paper_id: {'id': paper_id}),
    ):
        with pytest.raises(ValueError, match='does not look like a PDF'):
            callback({'title': 'Invalid PDF', 'pdf_path': str(source)}, 'alice')
        reserve.assert_not_called()
        summary.assert_not_called()
        assets.assert_not_called()
    assert not list(store.root.rglob('manifest.json'))
    assert not list(store.root.rglob('paper.pdf'))


@pytest.mark.parametrize('failure, error', [
    (b'<!DOCTYPE html><title>Access denied</title>', 'remote PDF did not return PDF bytes'),
    (b'', 'empty response'),
    (OSError('upstream fixture unavailable'), 'upstream fixture unavailable'),
])
def test_remote_failure_keeps_missing_identity_and_error(store, failure, error):
    def response(*args, **kwargs):
        if isinstance(failure, Exception):
            raise failure
        return io.BytesIO(failure)

    payload = {'title': 'Remote failure', 'pdf_path': 'https://example.test/paper.pdf',
               'status': 'registered'}
    with mock.patch.object(paper_store.urllib.request, 'urlopen', side_effect=response) as download:
        paper = store.register(payload, 'alice', operation_id='pdf-ingestion')
        assert paper['status'] == 'pdf-missing'
        path, manifest = store.manifest_for_paper_id(paper['id'])
        assert manifest['source']['pdf_url'] == payload['pdf_path']
        assert manifest['source']['pdf_download_error'] == 'download failed after 3 attempts: ' + error
        assert not (path.parent / 'paper.pdf').exists()
        assert not (path.parent / 'paper.pdf.download').exists()
        assert download.call_count == 3
        row, = intents()
        assert row['completed'] and row['actor'] == 'alice'
        assert store.register(payload, 'alice', operation_id='pdf-ingestion')['id'] == paper['id']
        assert download.call_count == 3
        assert len(intents()) == 1


@pytest.mark.parametrize('remote', [False, True])
def test_pdf_and_plain_analysis_remain_accepted(store, tmp_path, remote):
    data = b'%PDF-1.7\nfixture'
    analysis = tmp_path / 'analysis.md'
    analysis.write_text('# Plain analysis\n')
    source = tmp_path / 'input.pdf'
    source.write_bytes(data)
    with mock.patch.object(paper_store.urllib.request, 'urlopen', return_value=io.BytesIO(data)):
        paper = store.register({'title': 'Valid PDF', 'pdf_path': 'https://example.test/file' if remote else str(source),
                                'analysis_path': str(analysis)}, 'alice')
    path, _ = store.manifest_for_paper_id(paper['id'])
    assert (path.parent / 'paper.pdf').read_bytes() == data
    assert (path.parent / 'analysis.md').read_bytes() == analysis.read_bytes()
    assert paper['created_by'] == 'alice'


def test_copied_local_bytes_are_validated_before_publication(store, tmp_path):
    source = tmp_path / 'input.pdf'
    source.write_bytes(b'%PDF-1.7\nfixture')

    def changed_source(src, target):
        target.write_bytes(b'<html>source changed during copy</html>')

    with mock.patch.object(paper_store.shutil, 'copy2', side_effect=changed_source):
        with pytest.raises(ValueError, match='does not look like a PDF'):
            store.register({'title': 'Changing source', 'pdf_path': str(source)}, 'alice')
    assert not list(store.root.rglob('paper.pdf'))
    assert not any(row['completed'] for row in intents())


def test_registration_tasks_rollback_and_replay(store, monkeypatch):
    from management_portal.resources import business_tasks_store, registry_store
    from management_portal.features.paper import task_queue
    business_tasks_store.install()
    monkeypatch.setattr(paper_registration, 'get_paper_detail', lambda paper_id: {'id': paper_id})
    actor, paper_id = 'alice', 'paper_0123456789ab'
    payload = {'id': paper_id, 'title': 'Atomic registration'}
    def register():
        return paper_registration.register_paper(payload, actor, operation_id='registration-queue')
    original = task_queue.business_tasks.enqueue
    def fail_assets(connection, **kwargs):
        if kwargs['kind'] == 'paper-assets':
            raise RuntimeError('assets enqueue unavailable')
        return original(connection, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(task_queue.business_tasks, 'enqueue', fail_assets)
        with pytest.raises(RuntimeError, match='assets enqueue unavailable'):
            register()
    assert registry_store.get_registry_store().get('paper', paper_id) is None
    with business_tasks_store.database().read() as db:
        assert db.execute("SELECT count(*) FROM tasks WHERE payload->>'paper_id'=%s", (paper_id,)).fetchone()[0] == 0
    assert register() == register() == {'id': paper_id}
    with business_tasks_store.database().read() as db:
        rows = db.execute("SELECT kind,payload FROM tasks WHERE payload->>'paper_id'=%s ORDER BY kind", (paper_id,)).fetchall()
    assert [row['kind'] for row in rows] == ['paper-assets', 'paper-summary']
    assert all(row['payload']['paper_id'] == paper_id for row in rows)


def test_legacy_runs_reenter_queue_and_expire_once(store, monkeypatch):
    from management_portal.features.paper import task_migration, summaries, assets, task_queue
    from management_portal.resources import business_tasks_store, business_tasks_runtime
    business_tasks_store.install()
    monkeypatch.setattr(task_migration, 'PAPER_STORE', store)
    paper_id = store.register({'title': 'Legacy jobs'}, 'alice')['id']
    for kind in ('assets', 'summary'):
        paper_store._write_paper_run_record(paper_id, {'kind': kind, 'job_id': kind + '-fixture',
            'status': 'running', 'queued_at': 1, 'actor': 'old-author'})
    assert task_migration.verify() == {'missing': 2}
    assert task_migration.migrate()['candidates'] == {'assets': 1, 'summary': 1}
    assert task_migration.migrate(apply=True)['inserted'] == {'assets': 1, 'summary': 1}
    assert task_migration.migrate(apply=True)['inserted'] == {}
    task_queue.register_handlers()
    task_queue.register_handlers()
    with business_tasks_store.database().transaction() as db:
        rows = business_tasks_store.claim(db, 'fixture', business_tasks_runtime._HANDLERS, expired=True,
                                          limit=10, lease_seconds=30)
    assert len(rows) == 2
    for row in rows:
        assert 'actor' not in row['payload']
        _, expire = business_tasks_runtime._HANDLERS[row['kind']]
        expire(row['task_id'], row['payload'], 'deadline')
        expire(row['task_id'], row['payload'], 'second expiry')
        job = paper_store._paper_run_record_by_job_id(paper_id, row['payload']['job_id'])
        assert job['status'] == 'error' and job['error'] == 'deadline'
    assert task_migration.verify() == {}



def test_migrated_table_deadline_uses_creation_time(store):
    from management_portal.features.paper import task_migration, state_store, job_ownership
    from management_portal.resources import business_tasks_store
    business_tasks_store.install()
    state_store.append("exp_jobs", {"job_id": "old-exp", "created_at": 1, "created_by": "alice", "status": "running"})
    state_store.append("exp_jobs", {"job_id": "adopt", "created_at": 1, "status": "running", "usage": {"adoption": True}})
    assert task_migration.migrate(apply=True)["inserted"] == {"exp": 1}
    with business_tasks_store.database().read() as db:
        row, = db.execute("SELECT task_id,deadline_at FROM tasks WHERE kind='paper-exp'")
        assert row["task_id"] == "old-exp" and row["deadline_at"].timestamp() == 64801
    adapter = job_ownership.TableAdapter("exp_jobs")
    job_ownership.expire_task("old-exp", {}, "deadline", adapter=adapter)
    job_ownership.expire_task("old-exp", {}, "late callback", adapter=adapter)
    assert state_store.get("exp_jobs", "old-exp")["error"] == "deadline"
    assert state_store.get("exp_jobs", "adopt")["status"] == "running"


def test_migration_preserves_admitted_task_and_its_actor(store):
    from management_portal.features.paper import state_store, task_migration, task_queue
    from management_portal.resources import business_tasks_store

    business_tasks_store.install()
    state_store.append("collector_jobs", {
        "job_id": "collector-admitted", "created_at": 1, "created_by": "alice", "status": "running",
    })
    task_queue.enqueue("collection", "collector-admitted", {"actor": "alice"})
    assert task_migration.migrate(apply=True)["inserted"] == {}
    with business_tasks_store.database().read() as conn:
        row = conn.execute("SELECT payload FROM tasks WHERE kind='paper-collection' AND task_id='collector-admitted'").fetchone()
    assert row["payload"] == {"actor": "alice"}


def test_migrated_passive_jobs_wait_until_their_original_deadline(store):
    from datetime import datetime, timezone
    from management_portal.features.paper import task_queue
    from management_portal.resources import business_tasks_runtime, business_tasks_store

    business_tasks_store.install()
    task_queue.register_handlers()
    kinds = ("translation", "ccf", "summary", "assets", "registration-draft", "figure")
    with business_tasks_store.database().transaction() as conn:
        for kind in kinds:
            task_queue.enqueue(kind, "old", {"legacy": True, "paper_id": "paper-old", "job_id": "old"}, connection=conn,
                               created_at=datetime.now(timezone.utc).timestamp() - 3600)
        jobs = business_tasks_store.claim(conn, "fixture", ["paper-" + k for k in kinds],
                                          expired=False, limit=len(kinds), lease_seconds=30)
        assert len(jobs) == len(kinds)
        for job in jobs:
            run, _ = business_tasks_runtime._HANDLERS[job["kind"]]
            delay = run(job["task_id"], job["payload"])
            business_tasks_store.finish(conn, job, delay=delay)
        assert conn.execute("SELECT count(*) FROM tasks WHERE next_attempt_at=deadline_at").fetchone()[0] == len(kinds)
