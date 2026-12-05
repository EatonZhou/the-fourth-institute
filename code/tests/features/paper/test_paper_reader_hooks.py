"""
:module: workflow.paper
"""
from tests.support.paper_reader_hooks_test_support import setup_paper
from types import SimpleNamespace
from urllib.parse import urlsplit
import pytest

from management_portal.features.paper import http as http_paper; from management_portal.web import http_auth, http_responses, http_request_body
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
    assert production_service().recover_pending_deletions() == []
    assert bundle.exists()  # existing cleanup queue alone owns physical removal


def test_unused_delete_never_initializes_reader(tmp_path, monkeypatch):
    paper, bundle, store = setup_paper(tmp_path, monkeypatch)
    service = production_service()
    def tables():
        with service.database.database.read_current() as db:
            return db.execute("SELECT tablename FROM pg_tables WHERE schemaname=current_schema() AND tablename LIKE %s ORDER BY tablename", ('reader_%',)).fetchall()
    before = tables()
    assert not service.has_data(paper)
    assert store.delete_paper(paper)['paper_id'] == paper
    assert tables() == before
    assert not (bundle / 'reader-attachments').exists()


def test_official_delete_committed_cleanup_retry(tmp_path, monkeypatch):
    from management_portal.features.paper import reader_annotations as paper_reader_annotations
    paper, bundle, store = setup_paper(tmp_path, monkeypatch)
    service = production_service(); service.open('user_fixture', paper)
    from management_portal.features.paper import reader_documents
    original = reader_documents.purge_paper_records
    def fail(*args): raise RuntimeError('cleanup interrupted after unregister')
    monkeypatch.setattr(reader_documents, 'purge_paper_records', fail)
    with pytest.raises(RuntimeError, match='cleanup interrupted'):
        store.delete_paper(paper)
    assert is_deleted(paper)
    monkeypatch.setattr(reader_documents, 'purge_paper_records', original)
    assert production_service().recover_pending_deletions() == [{'paper_id': paper, 'state': 'done'}]
    assert bundle.exists()
