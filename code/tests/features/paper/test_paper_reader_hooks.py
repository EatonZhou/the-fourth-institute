"""
:module: workflow.paper
"""
from tests.support.paper_reader_hooks_test_support import reader_cleanup, setup_paper
from types import SimpleNamespace
import pytest

from management_portal.features.paper.reader_service import production_service
from management_portal.features.paper import store as paper_store
from management_portal.resources.directory.registrations import is_deleted


def test_official_routes_to_owner_and_delete(tmp_path, monkeypatch):
    paper, bundle, store = setup_paper(tmp_path, monkeypatch)
    reader = production_service()
    actor = 'user_fixture'
    doc = reader.open(actor,paper)['document']
    batch = {**doc,'operation_id':'hook','expected_revision':'0','format':'zotero-reader-v1','upserts':[],'deletes':[]}
    assert reader.commit(actor,batch)['revision'] == '1'
    assert reader.open(actor,paper)['revision'] == '1'
    (bundle / 'paper.pdf').write_bytes(b'%PDF-1.4 updated')
    assert reader.open(actor,paper)['document'] != doc
    from management_portal.features.paper.reader_annotations import Conflict
    with pytest.raises(Conflict):
        reader.commit(actor,{**batch,'operation_id':'stale'})
    with monkeypatch.context() as patch:
        other_library = paper_store.PaperStore(tmp_path / 'other-library')
        patch.setattr(other_library, 'manifest_for_paper_id',
                      lambda *args, **kwargs: pytest.fail('Reader used the default library during deletion'))
        patch.setattr(paper_store, 'PAPER_STORE', other_library)
        result = store.delete_paper(paper, actor='user_fixture')
    assert result['paper_id'] == paper and is_deleted(paper)
    assert reader._head(paper)
    with pytest.raises(KeyError):
        reader.open(actor, paper)
    route, objects, cause = reader_cleanup(paper)
    route.handler(objects, cause)
    assert not reader._head(paper)
    assert bundle.exists()  # existing cleanup queue alone owns physical removal


def test_unused_delete_never_initializes_reader(tmp_path, monkeypatch):
    paper, bundle, store = setup_paper(tmp_path, monkeypatch)
    service = production_service()
    def tables():
        with service.database.database.read_current() as db:
            return db.execute("SELECT tablename FROM pg_tables WHERE schemaname=current_schema() AND tablename LIKE %s ORDER BY tablename", ('reader_%',)).fetchall()
    before = tables()
    assert not service._head(paper)
    assert store.delete_paper(paper)['paper_id'] == paper
    assert tables() == before
    assert not (bundle / 'reader-attachments').exists()


def test_official_delete_committed_cleanup_retry(tmp_path, monkeypatch):
    from management_portal.features.paper import reader_documents
    from tests.support.paper_reader_annotations_test_support import batch

    paper, bundle, store = setup_paper(tmp_path, monkeypatch)
    reader = production_service()
    doc = reader.open('user_fixture', paper)['document']
    reader.commit('user_fixture', {**batch(), **doc})
    store.delete_paper(paper)
    route, objects, cause = reader_cleanup(paper)
    with pytest.raises(ValueError, match='matching Paper deletion'):
        route.handler(objects, 'different-operation')

    purge = reader_documents.purge_paper_records
    def interrupted(conn, paper):
        purge(conn, paper)
        raise RuntimeError('cleanup interrupted')
    with monkeypatch.context() as patch:
        patch.setattr(reader_documents, 'purge_paper_records', interrupted)
        with pytest.raises(RuntimeError, match='cleanup interrupted'):
            route.handler(objects, cause)
    with reader.database.read() as conn:
        assert conn.execute('SELECT count(*) FROM reader_annotations').fetchone()[0] == 1
    assert reader._head(paper)
    for _ in range(2):
        route.handler(objects, cause)
    with reader.database.read() as conn:
        for table in ('reader_annotations', 'reader_annotation_scopes', 'reader_attachment_heads'):
            assert conn.execute('SELECT count(*) FROM ' + table).fetchone()[0] == 0
    assert bundle.exists()


def test_leased_worker_resumes_reader_cleanup_after_lost_reply(tmp_path, monkeypatch):
    from management_common.state import cleanup_rpc
    from management_common.tasks import store as tasks

    paper, _, library = setup_paper(tmp_path, monkeypatch)
    reader = production_service()
    reader.open('user_fixture', paper)
    library.delete_paper(paper)
    _, _, cause = reader_cleanup(paper)
    from management_common.state import deletions
    from management_common.tasks.attempts import attempt_scope
    from tests.support.project_deletion_test_support import isolated_cleanup_worker
    isolated_cleanup_worker(monkeypatch)
    with tasks.database().transaction() as conn:
        job = tasks.claim_one(conn, 'reader-test', 'deletion-cleanup.resource', cause,
                              owner_service='ResourceService', lease_seconds=60)
    dispatch = cleanup_rpc.dispatch

    def lose_reply(attempt, step, recipient):
        dispatch(attempt, step, recipient)
        if step == 'reader:paper':
            raise ConnectionError('reader acknowledgement lost')

    with monkeypatch.context() as patch, attempt_scope(job):
        patch.setattr(cleanup_rpc, 'dispatch', lose_reply)
        with pytest.raises(ConnectionError, match='acknowledgement lost'):
            deletions.run_cleanup(cause, job['payload'])
    assert not reader._head(paper)
    # The first receiver committed. The sender restarts before saving its progress.
    cleanup_rpc.dispatch(job, 'reader:paper', 'ResourceService')
    with pytest.raises(PermissionError):
        cleanup_rpc.dispatch({**job, 'attempts': job['attempts'] + 1}, 'reader:paper', 'ResourceService')
