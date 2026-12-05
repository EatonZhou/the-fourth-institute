"""Paper maintenance reads and writes the isolated PostgreSQL instance.

:module: workflow.paper
"""
import pytest

from management_common.portal.database import portal_database
from management_common.tasks import store
from management_common.state import deletions
from management_portal.features.paper import state_store
from scripts.migrate_paper_history import migrate_jobs, migrate_keywords


def test_job_migration_repeats_without_admitting_inputs():
    db = portal_database(schema='paper')
    with db.transaction() as conn:
        store.enqueue(conn, kind='paper-summary', task_id='summary', actor='alice',
                      subject='paper_111111111111', payload={'run_data': {'summary_input': {
                          'schema': 'tfi.paper-summary-input.v1', 'phase': 'dispatching', 'receipt': {'event_id': 'original'}}}})
        store.enqueue(conn, kind='paper-review', task_id='discarded', actor='alice',
                      subject='paper_111111111111', payload={'title': 'Review'})
        store.record(conn, 'paper-review', 'discarded', terminal='cancelled',
                     merge={'result_ref': {'review_id': 'original-review', 'removed': True}})
        assert migrate_jobs(conn) == {'summary_markers': 1, 'review_deletions': 1}
        assert migrate_jobs(conn) == {'summary_markers': 0, 'review_deletions': 0}
        assert deletions.get(conn, 'paper-review-job', 'discarded')['parent_id'] == 'paper_111111111111'
        assert store.read_task(conn, 'paper-review', 'discarded')['result_ref'] == {'review_id': 'original-review'}
        state = store.read_task(conn, 'paper-summary', 'summary')['payload']['run_data']['summary_input']
        assert state == {'schema': 'tfi.paper-summary-input', 'phase': 'dispatching', 'receipt': {'event_id': 'original'}}
    assert not state_store.get('review_jobs', 'discarded')


def test_unfinished_missing_locator_blocks_transaction():
    db = portal_database(schema='paper')
    with pytest.raises(ValueError, match='without a verified input locator'), db.transaction() as conn:
        store.enqueue(conn, kind='paper-summary', task_id='unknown', actor='alice',
                      subject='paper_111111111111', payload={})
        migrate_jobs(conn)
    with db.read_current() as conn:
        assert not store.read_task(conn, 'paper-summary', 'unknown')


def test_project_missing_keyword_once(monkeypatch, tmp_path):
    from management_common.portal.database import _database_schema
    from management_portal.features.paper import store as papers
    from management_portal.resources.config import resource_database_schema
    from psycopg.types.json import Jsonb

    pid = 'paper_111111111111'
    src = tmp_path / 'items/2026/example/manifest.json'
    src.parent.mkdir(parents=True)
    src.write_text('{}')
    monkeypatch.setattr(papers.PAPER_STORE, 'items_root', tmp_path / 'items')
    monkeypatch.setattr(papers.PAPER_STORE, 'manifest_to_paper',
                        lambda *_: {'id': pid, 'title': 'Synthesis', 'has_pdf': False,
                                    'has_summary': False, 'has_analysis': False})
    db = portal_database(schema='workbenches')
    table = f'"{_database_schema(resource_database_schema())}".resource_index_records'
    with db.transaction() as conn:
        conn.execute(f'INSERT INTO {table} VALUES (%s,%s,%s)',
                     (pid, 'paper', Jsonb({'resource_id': pid,'resource_type':'paper','source':{'path':str(src)}})))
        assert migrate_keywords(conn) == 1
        assert migrate_keywords(conn) == 0
        assert 'synthesis' in conn.execute(f"SELECT record_json->>'_paper_keyword_text' FROM {table} "
                                           "WHERE resource_id=%s", (pid,)).fetchone()[0]


def test_deleting_review_records_identity_and_retains_task():
    db = portal_database(schema='paper')
    state_store.append('review_jobs', {'job_id': 'remove-me', 'paper_id': 'paper_111111111111',
                                       'title': 'First review', 'created_by': 'alice', 'status': 'queued'})
    assert state_store.delete('review_jobs', 'remove-me', actor='alice')['title'] == 'First review'
    assert not state_store.get('review_jobs', 'remove-me')
    with db.read_current() as conn:
        task = store.read_task(conn, 'paper-review', 'remove-me')
        assert task['state'] == 'cancelled' and 'removed' not in task['result_ref']
        deleted = deletions.get(conn, 'paper-review-job', 'remove-me')
        assert (deleted['parent_id'], deleted['deleted_by']) == ('paper_111111111111', 'alice')


def test_retire_empty_named_locks_only(tmp_path, monkeypatch):
    from management_common.portal import paths
    from scripts.migrate_paper_history import retire_unused_locks

    monkeypatch.setattr(paths, 'path', lambda key: tmp_path / key)
    directory = tmp_path / 'papers/_work/run_locks'
    directory.mkdir(parents=True)
    old = directory / ('a' * 64 + '.lock')
    old.touch()
    other = directory / 'summary.md'
    other.write_text('keep')
    with pytest.raises(ValueError, match='Unexpected lock'):
        retire_unused_locks(apply=True)
    assert old.exists() and other.read_text() == 'keep'
    other.unlink()
    assert retire_unused_locks(apply=False) == 1 and old.exists()
    assert retire_unused_locks(apply=True) == 1 and not old.exists()
    assert retire_unused_locks(apply=True) == 0
