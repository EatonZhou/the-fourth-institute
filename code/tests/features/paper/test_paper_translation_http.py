"""Public Paper Reader instruction retries and account binding.

:module: workflow.paper
"""
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from tests.features.paper.test_page_tools import call as call_tool, client
from tests.support.security_http_support import session_headers


@pytest.fixture
def translate(client, monkeypatch):
    from management_portal.features.paper import translation_service
    from management_portal.web.page_api_auth import authorize
    from tests.support.paper_translation_service_test_support import FakeGoogle, fake_engines, request

    google = FakeGoogle()
    service = translation_service.ReaderTranslationService(
        authenticate=authorize, execution=None, engines=fake_engines(google),
        authorize_document=lambda context, doc: translation_service.authorize_translation_document(
            authorize(context), doc))
    monkeypatch.setattr(translation_service, "production_service", lambda: service)

    def submit(operation_id, selection):
        body = dict(request("google"), operation_id=operation_id, document=selection)
        return call_tool(client, "RequestPaperReaderTranslation", {"expected_principal": "alice", "request": body})

    return submit, google


def test_paper_translation_without_article(translate, tmp_path, monkeypatch):
    from management_portal.features import registry
    from management_portal.features.paper import reader_service

    submit, google = translate
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4 paper")
    reader = reader_service.ReaderService(locate=lambda _: (tmp_path, pdf),
                                          authorize=lambda *_: None, deleted=lambda _: False)
    document = reader.open("alice", "paper_fixture")["document"]
    monkeypatch.setattr(reader.annotations, "read", Mock(side_effect=AssertionError("translation loaded annotations")))
    monkeypatch.setattr(reader_service, "production_service", lambda: reader)
    monkeypatch.setattr(registry, "FEATURES", tuple(f for f in registry.FEATURES if f.key != "article"))
    registry.contributions.cache_clear()
    try:
        missing = submit("absent", {"article_id": "article_0123456789ab", "pdf_version": "v1"})
        assert missing.status_code == 404, missing.text
        assert google.calls == 0
        translated = submit("paper", document)
        assert translated.status_code == 200, translated.text
        assert translated.json()["result"]["status"] == "succeeded" and google.calls == 1
        pdf.write_bytes(b"%PDF-new version")
        assert submit("changed", document).status_code == 409
        assert google.calls == 1
        reader.annotations.read.assert_not_called()
    finally:
        registry.contributions.cache_clear()


def test_article_translation_rejects_missing_and_superseded_builds(translate, monkeypatch):
    from management_portal.features.paper import translation_service

    submit, google = translate
    document = {"article_id": "article_0123456789ab", "pdf_version": "v1"}
    matches = Mock(side_effect=[FileNotFoundError("private/path.pdf"), False])
    monkeypatch.setattr(translation_service, "contribution", lambda hook: matches)
    missing = submit("missing", document)
    assert missing.status_code == 404 and "private/path.pdf" not in missing.text
    stale = submit("stale", document)
    assert stale.status_code == 409, stale.text
    matches.assert_called_with(actor="alice", article_id=document["article_id"], expected_version="v1")
    assert google.calls == 0


@pytest.mark.parametrize("operation,payload,field", [
    ("CommitPaperAnnotations", "batch", "revision"),
    ("RequestPaperReaderTranslation", "request", "task_id"),
])
def test_replay_uses_shared_instruction_receipt(client, monkeypatch, operation, payload, field):
    identifier = "reader-retry"
    result = ({"document": {}, "revision":"1", "acknowledged_operation_id":identifier}
              if payload=="batch" else {"status":"queued","task_id":"translation-id","total_ms":1})
    callback = Mock(return_value=result)
    from management_portal.features.paper import translation_service,reader_service
    owner = SimpleNamespace(request=callback,commit=callback)
    monkeypatch.setattr(translation_service if payload=="request" else reader_service,"production_service",lambda:owner)
    body = {"operation_id":identifier}
    if payload == "request":
        body.update(text="selected",source_language="en",target_language="zh",mode="google",document={})
    else:
        from management_portal.features.paper.reader_annotations import Attachment
        document = {"paper_id": "paper_0123456789ab", "attachment_id": "fixture", "attachment_version": "1"}
        body.update(document)
        owner.resolve_attachment = Mock(return_value=Attachment(**document))
    def call(principal, key):
        return client.post("/api/tools/execute",headers=session_headers(),json={
            "tool":"builtin:paper","operation":operation,"arguments":{"expected_principal":principal,payload:body},
            "idempotency_key":key})
    denied = call("bob",identifier+"-wrong-account")
    assert denied.status_code >= 400 and not callback.called
    first = call("alice",identifier)
    assert first.status_code == 200,first.text
    second = call("alice",identifier)
    assert second.status_code == 200,second.text
    assert second.json()["result"][field] == result[field]
    body["unexpected"] = True
    changed = call("alice",identifier)
    assert changed.status_code == 409
    callback.assert_called_once()
    if payload == "batch":
        owner.resolve_attachment.assert_called_once_with("alice", document)
