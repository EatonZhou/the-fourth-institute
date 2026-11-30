"""Shared test fixtures for resident conversation boundaries."""

from __future__ import annotations
from management_portal.society_service.resident import conversation_stream as resident_conversation_stream
import pytest
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.society_service import invariant_locks
from management_portal.society_service.resident.conversation_stream import ResidentConversationRepository
from management_portal.society_service.state_store import LineageDataStore


@pytest.fixture
def repository(tmp_path, monkeypatch):
    from tests.support.society_service_test_support import publish_registered_lineage_members
    monkeypatch.setattr(invariant_locks, "_ROOT_PROVIDER", lambda: tmp_path)
    repo = ResidentConversationRepository(
        LineageDataStore(), AgentDataStore(),
    )
    lineage_id = "lineage_111111111111"
    resident_ids = ("resident_111111111111", "resident_222222222222")
    repo.state_store.put_lineage_definition(
        lineage_id,
        {
            "lineage_id": lineage_id,
            "lineage_membership": "formal", "project_id": "", "title": "Test", "description": "",
            "revision": 0, "layout_revision": 0, "leader_resident_id": "",
            "created_at": "", "updated_at": "", "graph_updated_at": "", "layout_updated_at": "", "created_by": "sample_admin",
            "program": {"components": [], "wires": []},
            "nodes": [],
            "edges": [],
        },
        {},
    )
    publish_registered_lineage_members({
        "lineage_id": lineage_id,
        "nodes": [{"id": resident_id, "title": resident_id} for resident_id in resident_ids],
    })
    for resident_id in resident_ids:
        # Runtime fixtures consume the canonical read projection; paths are
        # owned by the Workspace table, never by the input identity record.
        canonical = repo.state_store.resident_record(resident_id)
        assert canonical["default_cwd"] == canonical["owned_workspace"]["path"]
    monkeypatch.setattr(resident_conversation_stream, "get_repository", lambda: repo)
    return repo


def message(index):
    return {
        "message_id": f"msg_{index:032x}", "role": "user", "author_id": "alice",
        "created_at": "2026-09-06T00:00:00Z",
        "content_parts": [{"type": "text", "text": f"message {index}"}],
    }
