"""Public Paper Reader instruction retries and account binding.

:module: workflow.paper
"""
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from tests.features.paper.test_page_tools import client
from tests.support.security_http_support import session_headers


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
