"""Interrupted reader deletion.

:module: workflow.paper
"""
import pytest


def test_inflight_annotation_and_unregister_share_paper_lock(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context
    from threading import Event

    from management_portal.features.paper.reader_service import production_service
    from management_portal.features.paper import reader_documents
    from tests.support.paper_reader_hooks_test_support import reader_cleanup, setup_paper
    from tests.support.paper_reader_annotations_test_support import batch

    paper, _, store = setup_paper(tmp_path, monkeypatch)
    reader = production_service()
    doc = reader.open('user_fixture', paper)['document']
    locked, deleting, resume = Event(), Event(), Event()
    original_lock = reader.annotations._locked
    original_gate = reader_documents.reader_gate

    def pause_writer(*args):
        result = original_lock(*args)
        locked.set()
        assert resume.wait(10)
        return result

    def observe_delete(paper_id, database=None):
        deleting.set()
        return original_gate(paper_id, database)

    monkeypatch.setattr(reader.annotations, '_locked', pause_writer)
    with ThreadPoolExecutor(max_workers=2) as pool:
        write = pool.submit(copy_context().run, reader.commit, 'user_fixture', {**batch(), **doc})
        try:
            assert locked.wait(10)
            monkeypatch.setattr(reader_documents, 'reader_gate', observe_delete)
            delete = pool.submit(copy_context().run, store.delete_paper, paper)
            assert deleting.wait(10)
            assert not delete.done()
        finally:
            resume.set()
        assert write.result(timeout=10)['revision'] == '1'
        assert delete.result(timeout=10)['paper_id'] == paper

    route, objects, cause = reader_cleanup(paper)
    route.handler(objects, cause)
    with pytest.raises(KeyError):
        reader.commit('user_fixture', {**batch(), **doc})
    assert not reader.has_data(paper)


def test_production_lookup_is_registered_only(tmp_path, monkeypatch):
    from management_portal.features.paper import store as paper_store, detail as paper_detail
    from management_portal.features.paper.reader_service import production_service
    pdf = tmp_path / 'paper.pdf'; pdf.write_bytes(b'%PDF-1.4')
    calls = []
    def lookup(paper, **options):
        calls.append(options)
        return tmp_path / 'manifest.json', {'paper_id': paper}
    def forbidden(*args, **kwargs): raise AssertionError('legacy lookup/scan')
    monkeypatch.setattr(paper_store.PAPER_STORE, 'manifest_for_paper_id', lookup)
    monkeypatch.setattr(paper_store.PAPER_STORE, 'manifest_to_paper', lambda m, p: {'_store_root': str(tmp_path), '_files': {'pdf': 'paper.pdf'}})
    monkeypatch.setattr(paper_store, '_paper_by_id', forbidden)
    monkeypatch.setattr(paper_detail, 'resolve_asset', forbidden)
    monkeypatch.setattr(paper_store.PAPER_STORE, 'manifest_paths', forbidden)
    service = production_service()
    assert service.locate('paper_0123456789ab') == (tmp_path, pdf)
    assert calls == [{'allow_scan': False, 'registered_only': True}]
