"""Interrupted reader deletion.

:module: workflow.paper
"""
import pytest
from management_portal.features.paper.reader_service import ReaderService
from management_portal.features.paper.reader_annotations import Conflict


@pytest.mark.parametrize("state,expected", [("unknown","pending"),("active","active"),("deleted","done")])
def test_recover_committed_gate(tmp_path,state,expected):
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF reader")
    paper = "paper_fixture"
    authority = ["active"]
    def make():
        return ReaderService(locate=lambda _: (tmp_path,pdf),authorize=lambda *_:None,
                             deleted=lambda _:authority[0]=="deleted", lifecycle_state=lambda _:authority[0])
    reader = make()
    document = reader.open("a",paper)["document"]
    with reader.database.transaction() as db:
        db.execute("UPDATE reader_attachment_heads SET deleting=true WHERE paper_id=%s",(paper,))
    authority[0] = state
    recovered = make()
    assert recovered.recover_pending_deletions() == [{"paper_id":paper,"state":expected}]
    if expected == "pending":
        with pytest.raises(Conflict):
            recovered.open("a",paper)
    if expected == "active":
        assert recovered.open("a",paper)["document"] == document
    if expected == "done":
        assert not recovered.has_data(paper)
    assert pdf.exists()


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
