""":importance: P3

:module: workflow.knowledge
"""
from __future__ import annotations

from tests.support.portal_asgi_test_support import post_browser_instruction
from tests.support.security_http_support import session_request
from management_portal.web.views import discussion_residents

from pathlib import Path
from types import SimpleNamespace

import pytest

from management_portal.hatg import isa_client; from management_portal.web import knowledge_item_chat_backend
from management_portal.web.knowledge_item_chat_backend import KnowledgeItemChatBackend


class _Resources:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.project_summary = "Shared goal"
        self.projects = ["project_test"]

    def get(self, resource_id, *, actor):
        assert actor == "alice"
        return {"resource_id": resource_id,
                "resource_type": "project" if resource_id.startswith("project_") else "article",
                "title": resource_id, "projects": list(self.projects)}

    def read_summary(self, resource_id):
        return {"text": self.project_summary}

    def resolve(self, resource_id, *, actor):
        return {"record": self.get(resource_id, actor=actor), "exists": True}

    def query(self, *, actor, projects, limit):
        assert actor == "alice"
        return {"resources": [], "total": 0}

    def read_content(self, resource_id: str, *, actor: str):
        return (
            self.path.read_bytes(),
            "text/markdown",
            {
                "resolved_path": str(self.path),
                "record": {
                    "resource_id": resource_id,
                    "title": "Test Article",
                    "type": "article",
                    "project_ids": list(self.projects),
                },
            },
        )


class _ResidentService:
    def __init__(self) -> None:
        self.invocations: list[tuple[dict, str]] = []

    def call(self, actor: str, instruction: str, arguments: dict, *, key: str = "") -> dict:
        self.invocations.append(({"instruction": instruction, "arguments": arguments, "idempotency_key": key}, actor))
        return {"message_id": "message_one"}


@pytest.fixture
def backend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    source = tmp_path / "article.md"
    source.write_text("# Current article\n\nBody", encoding="utf-8")
    service = _ResidentService()
    monkeypatch.setattr(
        'management_portal.web.knowledge_item_chat_backend.get_society_service',
        lambda: SimpleNamespace(
            workspace=SimpleNamespace(),
        ),
    )
    monkeypatch.setattr(isa_client, "call", service.call)
    def resolve_resource_lineage(*, actor, resource_type):
        assert actor == "alice"
        assert resource_type == "article"
        return "lineage_knowledge01"
    monkeypatch.setattr(discussion_residents, "resolve_resource_lineage", resolve_resource_lineage)
    monkeypatch.setattr(discussion_residents.resident_handoff, "lookup_invocation_resident", lambda **_: {
        "resident_id": "resident_knowledge01", "lineage_id": "lineage_knowledge01"})
    monkeypatch.setattr(
        discussion_residents.resident_handoff,
        "ensure_invocation_resident",
        lambda **_kwargs: {
            "resident_id": "resident_knowledge01",
            "lineage_id": "lineage_knowledge01",
        },
    )
    resources = _Resources(source)
    from management_portal.resources.providers import project
    monkeypatch.setattr(project, "project_summary", resources.read_summary)
    return KnowledgeItemChatBackend(resource_service=resources), service


def test_knowledge_item_state_projects_the_canonical_resident_chat(backend) -> None:
    """知识条目对话状态投影条目对应 Resident 的对话，初始上下文含条目 ID 和资源路径"""
    chat, _service = backend
    state = chat.get_state("alice", "article_test")
    assert state["username"] == "alice"
    assert state["resident_id"] == "resident_knowledge01"
    assert state["chat_workspace"]["target"]["id"] == "resident_knowledge01"
    assert state["chat_workspace"]["messages"] == []
    assert "article_test" in state["initial_context"]["context_text"]
    assert "资源路径" in state["initial_context"]["context_text"]


def test_explicit_settings_prepares_without_sending_and_reuses_discussion(backend, monkeypatch):
    """读取不创建；显式设置可在首条消息前创建并复用同一讨论，且不投递消息。"""
    chat, service = backend
    created = []
    identity = {"resident_id": "resident_knowledge01", "lineage_id": "lineage_knowledge01"}
    monkeypatch.setattr(discussion_residents.resident_handoff, "lookup_invocation_resident",
                        lambda **_: identity if created else {})

    def ensure(**kwargs):
        created.append(kwargs)
        return identity

    monkeypatch.setattr(discussion_residents.resident_handoff, "ensure_invocation_resident", ensure)
    state = chat.get_state("alice", "article_test")
    assert state["binding_state"] == "unbound"
    assert "模型" in state["chat_workspace"]["composer"]["meta"]
    assert not created
    with pytest.raises(ValueError, match="message required"):
        chat.prepare("alice", "article_test", "")
    with pytest.raises(ValueError, match="purpose"):
        chat.prepare("alice", "article_test", "", purpose="unknown")
    assert not created
    configured = chat.prepare("alice", "article_test", "", purpose="settings")
    assert configured["resident_id"] == identity["resident_id"]
    assert chat.get_state("alice", "article_test")["resident_id"] == configured["resident_id"]
    first_send = chat.prepare("alice", "article_test", "first real message")
    assert first_send["resident_id"] == configured["resident_id"]
    assert created[0]["resident_scope"] == created[1]["resident_scope"]
    assert not service.invocations, "preparation must never send a model task"
    monkeypatch.setattr(chat, "_item_snapshot", lambda *_: (_ for _ in ()).throw(PermissionError("revoked")))
    with pytest.raises(PermissionError, match="revoked"):
        chat.prepare("alice", "article_test", "", purpose="settings")
    assert len(created) == 2


def test_settings_preparation_route_forwards_intent_and_authenticated_actor(backend, monkeypatch):
    chat, service = backend
    monkeypatch.setattr("management_portal.web.knowledge_item_chat_backend.knowledge_item_chat_backend", chat)
    monkeypatch.setattr("management_portal.web.web_resources.get_resource_service", lambda: chat._resources)
    args = {"kb_id": "article_test", "purpose": "settings"}
    assert post_browser_instruction("PrepareKnowledgeChat", {**args, "actor": "mallory"}, username="alice")[0] == 400
    status, result = post_browser_instruction("PrepareKnowledgeChat", args, username="alice")
    assert status == 200
    assert result["username"] == "alice"
    assert result["resident_id"] == "resident_knowledge01"
    assert not service.invocations


def test_project_context_refreshes_for_existing_resident_and_validates_before_prepare(backend, monkeypatch):
    chat, service = backend
    first = chat.prepare("alice", "article_test", "first")
    assert "Shared goal" in first["initial_context"]["context_text"]
    chat._resources.project_summary = "Updated shared goal"
    second = chat.prepare("alice", "article_test", "second")
    assert second["resident_id"] == first["resident_id"]
    assert "Updated shared goal" in second["initial_context"]["context_text"]
    chat._resources.projects = ["project_test", "project_second"]
    monkeypatch.setattr(chat, "_ensure", lambda *a, **kw: pytest.fail("must validate project first"))
    with pytest.raises(ValueError, match="请选择"):
        chat.prepare("alice", "article_test", "ambiguous")
    with pytest.raises(PermissionError):
        chat.prepare("alice", "article_test", "unrelated", project_id="project_foreign")
    assert service.invocations == []


def test_knowledge_resource_identity_must_match_resolution(tmp_path: Path) -> None:
    """读取到的资源 ID 与解析结果不一致时，知识条目对话拒绝加载"""
    source = tmp_path / "article.md"
    source.write_text("body", encoding="utf-8")

    class Wrong(_Resources):
        def read_content(self, resource_id: str, *, actor: str):
            data, content_type, resolved = super().read_content(resource_id, actor=actor)
            resolved["record"]["resource_id"] = "article_other"
            return data, content_type, resolved

    chat = KnowledgeItemChatBackend(resource_service=Wrong(source))
    with pytest.raises(ValueError, match="mismatch"):
        chat.get_state("alice", "article_test")


def test_repo_chat_resolves_directory_for_read_and_prepare(backend, tmp_path, monkeypatch):
    """Repo 根不是字节文档；聊天读取与准备均授权解析目录，沿用 Resident 入口。"""
    from urllib.parse import urlparse
    from management_portal.web.http_knowledge import KnowledgeHttp
    chat, service = backend
    repo_id = "repo_123456789abc"
    directory = tmp_path / "wt-sim53"
    directory.mkdir()
    calls = []

    class RepoResources:
        denied = False

        def resolve(self, address, *, actor):
            calls.append((address, actor))
            if self.denied:
                raise PermissionError("revoked")
            assert address == repo_id and actor == "alice"
            return {"resource_type": "repo", "target_kind": "repo", "exists": True,
                    "checkout_path": str(directory),
                    "record": {"resource_id": repo_id, "resource_type": "repo", "name": "ArchExplorer"}}

        def read_content(self, *args, **kwargs):
            raise AssertionError("repo root 没有字节内容")

    resources = RepoResources()
    chat._resources = resources
    monkeypatch.setattr(discussion_residents, "resolve_resource_lineage",
                        lambda **kw: "lineage_knowledge01" if kw["resource_type"] == "repo" else None)
    monkeypatch.setattr(discussion_residents.resident_handoff, "lookup_invocation_resident", lambda **_: {})
    prepared = []

    def ensure(**kwargs):
        prepared.append(kwargs)
        return {"resident_id": "resident_knowledge01", "lineage_id": "lineage_knowledge01"}

    monkeypatch.setattr(discussion_residents.resident_handoff, "ensure_invocation_resident", ensure)
    checked = []
    monkeypatch.setattr("management_portal.web.knowledge_item_chat_backend.knowledge_item_chat_backend", chat)
    monkeypatch.setattr("management_portal.web.http_responses._serve_json", lambda request, status, body: (status, body))
    monkeypatch.setattr("management_portal.web.web_resources._require_resource", lambda resource, actor: checked.append((resource, actor)))
    status, state = KnowledgeHttp().get_api_item_chat(session_request("alice"),
        urlparse(f"/knowledge/api/item-chat?kb_id={repo_id}"), "mallory")
    assert status == 200 and state["binding_state"] == "unbound"
    assert state["chat_workspace"]["composer"]["can_send"]
    assert checked == [(repo_id, "alice")]
    assert state["item"]["path"] == str(directory)
    assert state["item"]["title"] == "ArchExplorer"
    assert repo_id in state["initial_context"]["context_text"]
    assert service.invocations == [], "reading must not create or send a conversation"
    assert chat.prepare("alice", repo_id, "", purpose="settings")["resident_id"]
    assert chat.prepare("alice", repo_id, "inspect")["resident_id"]
    assert service.invocations == [], "preparation must not send a model task"
    assert calls == [(repo_id, "alice")] * 3
    assert [entry["title"] for entry in prepared] == ["ArchExplorer"] * 2
    resources.denied = True
    for operation in [lambda: chat.get_state("alice", repo_id),
                      lambda: chat.prepare("alice", repo_id, "inspect")]:
        with pytest.raises(PermissionError, match="revoked"):
            operation()
    assert service.invocations == []
