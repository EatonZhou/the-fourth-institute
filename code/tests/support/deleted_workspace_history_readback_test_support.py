"""Shared test fixtures for resident deleted workspace v31 integration."""

from types import SimpleNamespace
import pytest
from management_portal.society_service.resident import workspace_registration
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.society_service.lineage import storage as lineage_storage; from management_portal.society_service.resident import catalog as resident_catalog, conversation_stream as resident_conversation_stream; from management_portal.society_service import resource_client
from management_portal.society_service.resident.conversation_stream import ResidentConversationRepository
from management_portal.society_service.state_store import LineageDataStore


RID = "resident_333333333333"


DELETED = "2026-10-08T00:00:00Z"


@pytest.fixture
def sparse_history(tmp_path, monkeypatch):
    store = LineageDataStore()
    from management_common.state import deletions
    with store.database.transaction() as connection:
        deletions.record(connection, "resident", RID, cause="fixture-historical-deletion",
                         deleted_by="sample_admin", title="Known historical title", deleted_at=DELETED)
        assert connection.execute("SELECT 1 FROM residents WHERE resident_id=%s", (RID,)).fetchone() is None
    agents = AgentDataStore()
    agents.ensure_agent(RID, actor_ref="fixture")
    agents.display_chat_message(RID, {
        "message_id": "msg_33333333333333333333333333333333", "role": "user", "author_id": "sample_admin",
        "content_parts": [{"type": "text", "text": "Stored historical evidence"}],
        "created_at": "2026-10-07T00:00:00Z",
    })
    catalog = resident_catalog.ResidentCatalog(tmp_path, store)
    repository = ResidentConversationRepository(store, agents)
    monkeypatch.setattr(resident_catalog, "get_catalog", lambda: catalog)
    monkeypatch.setattr(resident_conversation_stream, "get_repository", lambda: repository)
    def paths(ids, *, connection=None, include_deleted=False):
        assert not list(ids), "Deleted identity must not hydrate Workspace paths"
        return {}
    def unexpected_folder(*args, **kwargs):
        raise AssertionError("Deleted identity must not derive a Lineage folder")
    monkeypatch.setattr(workspace_registration, "registered_paths", paths)
    monkeypatch.setattr(lineage_storage, "lineage_folder_for_project", unexpected_folder)
    return SimpleNamespace(store=store, catalog=catalog, agents=agents,
                           trace=agents.trace_sequence_id(RID), trace_length=agents.trace_length(RID))
