"""Shared test fixtures for conversation projection authority."""

from __future__ import annotations
from pathlib import Path

import pytest
from typing import Any
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.society_service.resident.conversation_stream import ResidentConversationRepository
from management_portal.society_service.state_store import LineageDataStore
from tests.support.database_test_support import register_owned_workspace


RESIDENT = "resident_aaaaaaaaaaaa"


def _create_resident(connection, resident_id: str = RESIDENT) -> None:
    # Seed only the identity needed by Conversation storage and the owned
    # Workspace every live Resident row names. Lifecycle is outside these
    # repository contracts.
    connection.execute(
        """
        INSERT INTO residents(
            resident_id, title, backend,
            created_at, updated_at, created_by, owned_workspace_id
        ) VALUES (%s, '', 'codex', NULL, NULL, '', %s)
        """,
        (resident_id, register_owned_workspace(connection, resident_id)),
    )


def _repository(tmp_path: Path) -> ResidentConversationRepository:
    state_store = LineageDataStore()
    state_store.database.write(_create_resident)
    agent_data = AgentDataStore()
    agent_data.ensure_agent(RESIDENT, actor_ref="sample_admin")
    return ResidentConversationRepository(
        state_store,
        agent_data,
    )


def _message(message_id: str, content: str, at: str, role: str = "user") -> dict[str, Any]:
    return {
        "message_id": message_id,
        "role": "agent" if role == "assistant" else role,
        "content_parts": [{"type": "text", "text": content}],
        **({"author_id": "sample_admin"} if role == "user" else {}),
        "created_at": at,
    }


@pytest.fixture
def conversation_repository(monkeypatch):
    from management_portal.society_service.resident import conversation_stream

    def create(path):
        repository = _repository(path)
        monkeypatch.setattr(conversation_stream, "get_repository", lambda: repository)
        return repository

    return create
