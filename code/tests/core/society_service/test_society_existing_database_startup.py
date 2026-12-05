"""Existing storage is consumed by each feature, not gated as one schema.

:module: platform.data
"""
import pytest
from types import SimpleNamespace
from psycopg.errors import UndefinedTable

from management_portal.execution.agent_data.data_store import get_agent_data_store
from management_portal.execution.service_rpc import agent_data_schema_marker
from management_portal.runtime import runtime_status
from management_portal.society_service.resident import catalog as resident_catalog, reporting as resident_reporting; from management_portal.society_service import state_store
from management_portal.society_service.resident import conversation_stream as resident_conversation_stream
from tests.support.team_workflow_test_support import team, instruction  # noqa: F401
from tests.support.cross_owner_storage_test_support import owners, ACTOR  # noqa: F401


@pytest.mark.parametrize("value", [False, [], "", {"initiative":"off"}])
def test_optional_default_does_not_mask_corrupt_policy(value):
    with pytest.raises(ValueError):
        resident_reporting.configured({"reporting":value})


def test_existing_residents_and_conversation_work_without_schema_marker(team):
    catalog = resident_catalog.get_catalog()
    db = catalog.state_store.database
    rid = team.target["resident_id"]
    repo = resident_conversation_stream.get_repository()
    mid = "msg_startup_compatibility"
    repo.append_message(rid, {"message_id":mid,"role":"user","author_id":ACTOR,
        "content_parts":[{"type":"text","text":"persisted body"}]})
    repo.set_input_state(rid, mid, "completed")
    with db.read() as c:
        assert c.execute("SELECT to_regclass(current_schema() || '.lineage_meta')").fetchone()[0] is None
    reopened = state_store.LineageDataStore(db)
    assert any(item["resident_id"] == rid for item in reopened.residents.all_residents())
    listed = instruction(team,"SearchResidents",{"resident_ids":[rid]})
    assert listed.status == "committed", listed.error
    assert listed.result["residents"][0]["resident_id"] == rid
    detail = instruction(team,"GetResident",{"resident_id":rid})
    assert detail.status == "committed", detail.error
    settings = instruction(team,"GetResidentSettings",{"resident_id":rid})
    assert settings.status == "committed", settings.error
    assert settings.result["reporting"] == {"initiative":"off","quality":"medium"}
    ordinary = instruction(team,"UpdateResidentSettings",{
        "resident_id":rid,"changes":{"allow_subagents":True}})
    assert ordinary.status == "committed", ordinary.error
    snapshot = instruction(team,"GetConversation",{"resident_id":rid,"input_message_id":mid})
    assert snapshot.status == "committed", snapshot.error
    assert snapshot.result["messages"][0]["message_id"] == mid


def test_missing_core_table_fails_only_when_accessed(team):
    db = resident_catalog.get_catalog().state_store.database
    try:
        db.write(lambda c:c.execute("ALTER TABLE residents RENAME TO startup_saved_residents"))
        reopened = state_store.LineageDataStore(db)
        with pytest.raises(UndefinedTable, match="residents"):
            reopened.residents.all_residents()
    finally:
        db.write(lambda c:c.execute("ALTER TABLE startup_saved_residents RENAME TO residents"))


def test_runtime_ready_without_descriptive_agent_metadata(team, monkeypatch):
    store = get_agent_data_store()
    monkeypatch.setattr(runtime_status, "exchange",
                        lambda *_args, **_kwargs: agent_data_schema_marker(SimpleNamespace(agent_data=store), {}))
    status = runtime_status.portal_runtime_status()
    assert status["ready"] is True and status["ok"] is True
    assert status["agent_data"]["actual_schema"] == store.health()["schema"]
    assert "compatible" not in status["agent_data"]


def test_health_keeps_actual_metadata_read_errors_visible(team, monkeypatch):
    def unavailable(*args, **kwargs):
        raise RuntimeError("schema read unavailable")

    monkeypatch.setattr(runtime_status, "exchange", unavailable)
    status = runtime_status.portal_runtime_status()
    assert status["ok"] is False and status["ready"] is False
    assert status["state"] == "unavailable" and "schema read unavailable" in status["detail"]
