"""Shared test fixtures for resident conversation deleted contract."""

import pytest
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.society_service.resident.conversation_stream import ResidentConversationRepository
from management_portal.society_service.state_store import LineageDataStore
from tests.support.database_test_support import register_owned_workspace


@pytest.fixture
def active_repository():
    # This tests the database admission boundary, without ResourceService's
    # independently owned publication pipeline or filesystem projections.
    store = LineageDataStore()
    agents = AgentDataStore()
    for rid in ("resident_111111111111", "resident_222222222222"):
        store.database.write(lambda connection, rid=rid: connection.execute(
            "INSERT INTO residents(resident_id,title,owned_workspace_id) VALUES (%s,%s,%s)",
            (rid, rid, register_owned_workspace(connection, rid)),
        ))
        agents.ensure_agent(rid, actor_ref="fixture")
    return ResidentConversationRepository(store, agents)
