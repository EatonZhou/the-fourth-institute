"""Current PDF and content-scoped annotations.

:module: workflow.paper
"""
from hashlib import sha256
import os
import pytest
from management_portal.features.paper.reader_service import ReaderService
from management_portal.features.paper.reader_annotations import Conflict
from tests.support.paper_reader_annotations_test_support import batch


def test_original_pdf_and_content_scopes(tmp_path):
    pdf = tmp_path / "current.pdf"
    data = b"%PDF-1.7 original"
    pdf.write_bytes(data)
    def authorize(actor, paper):
        if actor == "revoked":
            raise PermissionError()
    reader = ReaderService(locate=lambda _: (tmp_path,pdf), authorize=authorize, deleted=lambda _:False)
    doc = reader.open("a","paper_fixture")["document"]
    assert doc["attachment_version"] == sha256(data).hexdigest()
    with reader.pdf("a",doc) as stream:
        assert os.path.samestat(pdf.stat(),os.fstat(stream.fileno()))
    reader.commit("a",{**batch(),**doc})
    assert reader.read("b",doc)["annotations"] == []
    pdf.write_bytes(b"%PDF replacement")
    with pytest.raises(Conflict):
        reader.pdf("a",doc)
    replacement = reader.open("a","paper_fixture")
    assert replacement["annotations"] == []
    assert replacement["document"]["attachment_id"] == doc["attachment_id"]
    with pytest.raises(Conflict):
        reader.read("a",doc)
    pdf.write_bytes(data)
    assert reader.open("a","paper_fixture")["annotations"][0]["id"] == "NOTE0001"
    with pytest.raises(PermissionError):
        reader.pdf("revoked",doc)
    assert list(tmp_path.rglob("*.pdf")) == [pdf]


def test_invalid_source_leaves_no_head(tmp_path):
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"not a PDF")
    reader = ReaderService(locate=lambda _: (tmp_path,pdf), authorize=lambda *_:None, deleted=lambda _:False)
    with pytest.raises(ValueError, match="PDF signature"):
        reader.open("a","paper_fixture")
    assert not reader.has_data("paper_fixture")
