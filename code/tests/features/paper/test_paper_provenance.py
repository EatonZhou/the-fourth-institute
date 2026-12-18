"""
:module: workflow.paper
"""
from management_portal.features.paper import metadata
import json
import pytest
from management_portal.features.paper import provenance as p


def test_explicit_empty_inventory_never_expands_to_all_papers(monkeypatch):
    """空列表和空查询值均限定为空，只有省略 paper_id 才枚举全库。"""
    from urllib.parse import urlsplit
    from management_portal.features.paper import http

    visible, hidden = "paper_111111111111", "paper_222222222222"
    papers = {pid: {"id": pid} for pid in (visible, hidden)}
    scans = []
    reads = []

    def all_papers():
        scans.append(True)
        return list(papers.values())

    monkeypatch.setattr(p, "_all_papers", all_papers)
    monkeypatch.setattr(p, "_paper_by_id", papers.get)
    monkeypatch.setattr(p.permission_system, "permitted_ids", lambda actor, op, key, ids: set(ids) & {visible})
    monkeypatch.setattr(p, "read_artifact", lambda paper, kind: reads.append((paper["id"], kind)))
    monkeypatch.setattr(http.http_auth, "_get_agent_api_auth", lambda request: "alice")
    monkeypatch.setattr(http.page_api_auth, "authorize", lambda auth: auth)
    monkeypatch.setattr(http.http_responses, "_serve_json", lambda request, status, data: (status, data))
    path = "/paper/api/papers/provenance-candidates"
    route = next(r for r in http.routes(None) if r.path == path)

    def get(query):
        return route.handler(None, urlsplit(path + "?" + query), "")

    empty = {"visible_papers": 0, "candidates": []}
    assert p.inventory("alice", []) == empty
    for query in ("paper_id=", "paper_id", "paper_id=%20", f"paper_id={hidden}", "paper_id=missing"):
        assert get(query) == (200, empty)
    assert not reads
    assert get(f"paper_id=&paper_id={visible}&paper_id={visible}&paper_id={hidden}")[1]["visible_papers"] == 1
    assert reads == [(visible, "analysis"), (visible, "summary")]
    assert not scans
    assert get("")[1]["visible_papers"] == 1
    assert len(scans) == 1


@pytest.mark.parametrize("provider,account,model", [("kimi", "kimi-subscription", "kimi-old"), ("codex", "other-agent-account", "gpt-old")])
def test_original_execution_not_current_resident(monkeypatch, provider, account, model):
    calls = []
    def call(actor, instruction, args):
        calls.append(instruction)
        assert instruction == "GetMessage"
        return {"message": {"message_id": "reply", "author_id": "resident_test", "created_at": "2026-01-01T00:00:00Z",
            "generation_source": {"provider": provider, "account_id": account, "model": model, "model_evidence": "execution_request", "execution_id": "old-execution"},
            "usage": {"input_tokens": 20, "output_tokens": 10, "total_tokens": 30}}}
    monkeypatch.setattr(p.isa_client, "call", call)
    usage = {"generated_at": "2026-01-02T00:00:00Z", "model": "new-model", "model_evidence": "resident_current_settings",
        "generation_source": {"resident_id": "resident_test", "reply_message_id": "reply"}}
    resolved, status = p.resolve_usage(usage, "content", "caller")
    assert resolved["model"] == model and resolved["account_id"] == account
    assert resolved["total_tokens"] == 30 and status == "resolved"
    assert p.resolve_usage(resolved, "content", "caller")[1] == "complete"
    assert calls == ["GetMessage"]


def test_api_record_is_preserved_without_agent_or_model_call(monkeypatch):
    monkeypatch.setattr(p.isa_client, "call", lambda *a: pytest.fail("must not call a model or Resident"))
    usage = {"api_id": "kimi-api", "provider": "moonshot", "model": "kimi-k2.6", "account_id": "api-account", "total_tokens": 42}
    assert p.resolve_usage(usage, "existing summary", "caller") == (usage, "complete")


def test_missing_reply_model_uses_original_scheduler_request(monkeypatch):
    from management_portal.execution import service
    from types import SimpleNamespace
    calls = []
    monkeypatch.setattr(p.isa_client, "call", lambda *a: {"message": {"message_id": "reply", "author_id": "resident_test",
        "generation_source": {"execution_id": "old-execution", "provider": "kimi", "account_id": "old-account"}}})
    def source(execution_id, *, actor):
        calls.append((execution_id, actor))
        return {"execution_id": execution_id, "resident_id": "resident_test", "model": "original-request-model", "model_evidence": "execution_request"}
    monkeypatch.setattr(service, "get_execution_service", lambda: SimpleNamespace(generation_source=source))
    result, status = p.resolve_usage({"generation_source": {"resident_id": "resident_test", "reply_message_id": "reply"}}, "existing body", "caller")
    assert result["model"] == "original-request-model" and result["account_id"] == "old-account"
    assert result["model_evidence"] == "execution_request" and calls == [("old-execution", "caller")]


def test_agent_authored_header_and_explicit_unknown_override(tmp_path, monkeypatch):
    path = tmp_path / "summary.md"
    path.write_text('---\ngenerated_by: resident_other\nreply_message_id: original\nmodel: obsolete\ngenerated_at: 123\n---\nExisting content')
    metadata.write("usage", path, {"model": "未记录"})
    monkeypatch.setattr(p, "_paper_store_file", lambda *a: path)
    artifact = p.read_artifact({}, "summary")
    usage = artifact[3]
    assert usage["model"] == "未记录"
    assert usage["generation_source"]["resident_id"] == "resident_other"
    assert usage["generation_source"]["reply_message_id"] == "original"


def test_source_newer_than_artifact_is_rejected(monkeypatch):
    monkeypatch.setattr(p.isa_client, "call", lambda *a: {"message": {"message_id": "r", "author_id": "resident_test", "created_at": "2026-02-01T00:00:00Z"}})
    with pytest.raises(ValueError, match="newer"):
        p.resolve_usage({"generated_at": "2026-01-01T00:00:00Z", "generation_source": {"resident_id": "resident_test", "reply_message_id": "r"}}, "body", "caller")


def test_direct_agent_summary_requires_unique_text_and_time(monkeypatch):
    body = "An existing summary written by another Agent."
    message = {"message_id": "r", "author_id": "resident_test", "created_at": "2026-01-01T00:00:00Z",
        "content_parts": [{"type": "text", "text": body}], "generation_source": {"model": "old", "account_id": "account-at-time", "provider": "kimi"}}
    def call(actor, instruction, args):
        assert actor == "caller"
        if instruction == "SearchResidentMessages":
            assert args == {"resident_ids": ["resident_test"], "query": body, "limit": 200}
            return {"results": [{"message": message}]}
        assert instruction == "GetMessage" and args == {"resident_id": "resident_test", "message_id": "r"}
        return {"message": message}
    monkeypatch.setattr(p.isa_client, "call", call)
    result, _ = p.resolve_usage({"generated_at": "2026-01-02T00:00:00Z", "generation_source": {"resident_id": "resident_test"}}, body, "caller")
    assert result["model"] == "old" and result["account_id"] == "account-at-time"


@pytest.mark.parametrize("kind", ["analysis", "summary"])
def test_refresh_preserves_content_and_skips_repeat(tmp_path, monkeypatch, kind):
    path = tmp_path / (kind + ".md")
    path.write_text("Existing artifact; never regenerate me.")
    raw = path.read_bytes()
    usage = {"api_id": "kimi-api", "provider": "kimi", "model": "original", "account_id": "old-account", "total_tokens": 10}
    metadata.write("usage", path, usage)
    before = p._usage_bytes(path)
    monkeypatch.setattr(p, "_all_papers", lambda: [{"id": "paper_test"}])
    monkeypatch.setattr(p, "_paper_by_id", lambda pid: {"id": pid})
    monkeypatch.setattr(p, "_paper_store_file", lambda *a: path)
    monkeypatch.setattr(p.permission_system, "permitted_ids", lambda *a: ["paper_test"])
    result = p.refresh({"paper_id": "paper_test", "kind": kind, "apply": True,
        "expected_sha256": p.digest(raw), "expected_usage_sha256": p.digest(before)}, "caller")
    assert result["status"] == "complete" and not result["applied"]
    assert path.read_bytes() == raw and p._usage_bytes(path) == before
