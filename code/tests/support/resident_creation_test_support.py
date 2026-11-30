"""Shared fixtures and builders for resident folder creation contract."""

from __future__ import annotations

from tests.support.agent_data_test_support import register_session, session_route_id
from management_portal.society_service.resident import backend as resident_backend
from management_portal.society_service.resident import catalog as resident_catalog
from management_portal.society_service.domain_ports import execution_port
from tests.support.execution_layer_test_support import bind_test_execution_owner
from tests.support.society_service_test_support import install_resource_boundary
from pathlib import Path
import pytest
from management_portal.execution.agent_data.data_store import get_agent_data_store
from management_portal.society_service.lineage import state as lineage_state, resident_nodes as lineage_resident_nodes, graph_edits as lineage_graph_edits; from management_portal.society_service.resident import domain as resident_domain, lineage as resident_lineage
from management_portal.society_service.resident import record_domain as resident_record_domain
from management_portal.society_service import project_domain
from management_portal.society_service.lineage import aggregate as lineage_aggregate
from management_portal.society_service import project_folders
from tests.support.instance_test_support import lineage_folders


CANONICAL_RESIDENT_TARGETS = lineage_state._resident_targets


@pytest.fixture()
def future_creation_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> Path:
    lineage_root = tmp_path / "portal_lineages"
    lineage_root.mkdir()
    monkeypatch.setattr(lineage_aggregate, "DATA_ROOT", lineage_root)
    lineage_folders(monkeypatch, lineage_root / "lineages", projects=lineage_root / "projects")
    # Deleted Residents' quota overrides are forgotten in the Execution store.
    monkeypatch.setattr(execution_port, "forget_binding_quota_overrides", lambda binding_ids: {"removed": 0})
    install_resource_boundary(monkeypatch, synthetic_residents=False)
    # A Resident created in a Project defaults to the Project directory as its workspace.
    project_root = tmp_path / "project_test"
    project_root.mkdir(exist_ok=True)
    monkeypatch.setattr(project_folders, "project_root_for_id", lambda _project_id: project_root)
    monkeypatch.setattr(project_domain, "PROJECTS_ROOT", tmp_path)
    # This disposable instance follows installation's explicit dependency
    # migration. Production deletion never initializes or backfills the index.
    from management_portal.resource_composition import initialize_installed_dependencies
    store = resident_catalog.get_catalog().state_store
    with store.database.transaction() as connection:
        initialize_installed_dependencies(connection)
    bind_test_execution_owner(tmp_path, monkeypatch, request)
    return lineage_root


def _new_session_payload(title: str) -> dict:
    return {
        "title": title,
        "project_id": "project_test",
        "backend": "codex",
        "mode": "new_session",
    }


def _delete_member(resident_id: str, actor: str = "sample_admin") -> dict:
    """Delete one Lineage member the way DeleteResident does."""
    lineage_id = resident_catalog.get_catalog().get(resident_id)["lineage_id"]
    return lineage_graph_edits.delete_lineage_graph_objects(
        lineage_id, {"resident_ids": [resident_id]}, actor, include_lineage=False,
    )


def _add_created_resident_to_lineage(
    root: dict,
    created_resident_id: str,
    actor: str = "sample_admin",
) -> None:
    created_resident_record = resident_catalog.get_catalog().get(created_resident_id)
    created_resident_record["workspace_path"] = root["workspace_path"]
    updated = lineage_resident_nodes.add_registered_resident_node(
        created_resident_record,
        actor,
    )
    assert updated is not None


def _append_conversation_turn(
    resident_id: str,
    index: int,
) -> None:
    store = get_agent_data_store()
    record = resident_record_domain.find_resident(resident_id)
    if not resident_backend.record_session_id(record):
        record = _activate_created_resident(resident_id)
    session = store.ensure_provider_session(
        provider='codex', backend_route_id=session_route_id(record),
        backend_session_id=resident_backend.record_session_id(record),
        agent_id=resident_id, actor_ref='sample_admin',
    )
    execution_id = f'execution-fixture-{resident_id}-{index}'
    turn_id = f'01a00000-0000-7000-8000-{index + 1:012d}'
    store.begin_execution(execution_id=execution_id, agent_id=resident_id,
                          actor_ref='sample_admin', provider='codex', started_at=f'2026-08-20T00:{index:02d}:00Z')
    store.bind_execution_provider_session(
        execution_id,
        provider_session_ref=session['provider_session_ref'],
    )
    user_message_id = _context_user_message_id(index)
    accepted = store.display_chat_message(resident_id, {
        "execution_id": execution_id, "provider_turn_id": turn_id,
        "message_id": user_message_id, "role": "user", "author_id": "sample_admin",
        "content_parts": [{"type": "text", "text": f"question {index}"}],
        "created_at": f"2026-08-20T00:{index:02d}:00Z",
    })
    answer = {
        "execution_id": execution_id, "provider_turn_id": turn_id,
        "message_id": f"msg_{index + 10_000:032x}", "role": "agent",
        "content_parts": [{"type": "text", "text": f"answer {index}"}],
        "reply_to_message_id": user_message_id,
        "created_at": f"2026-08-20T00:{index:02d}:30Z",
    }
    from management_portal.execution.message_projection import message_facts
    answer_segment = store.put_segment(segment_type="model", content=f"answer {index}",
        execution_id=execution_id, created_by_agent_id=resident_id,
        metadata={"role": "assistant", "kind": "final_answer", "message": message_facts(answer)})
    store.append_agent_segments(resident_id, [answer_segment], actor_ref="sample_admin")
    store.finish_execution(execution_id, status='completed', provider_turn_id=turn_id)


def _context_user_message_id(index: int) -> str:
    return f"msg_{index + 1:032x}"


def _activate_created_resident(resident_id: str) -> dict:
    record = resident_record_domain.find_resident(resident_id)
    assert record is not None
    register_session(
        record,
        f"01a00000-0000-7000-8000-{resident_id[-12:]}",
        backend_route_id="zero",
    )
    activated = resident_record_domain.find_resident(resident_id)
    assert activated is not None
    return activated


def exercise_workspace_handoff_binding(
    future_creation_store: Path,
) -> None:
    """fork 出的 Resident 挂载来源 Workspace 后，workspaces.md 记下其路径和 ID"""
    record = resident_domain.register_resident(
        _new_session_payload("Same Workspace Handoff"),
        "sample_admin",
    )
    _append_conversation_turn(record['resident_id'], 0)
    detail = resident_domain.create_resident_full_context_fork(
        record["resident_id"],
        "sample_admin",
        "lineage:test:continue-existing-workspace",
        defer_backend_start=True,

    )
    created_resident_id = detail["resident_id"]
    _add_created_resident_to_lineage(record, created_resident_id)
    source_binding = record["owned_workspace"]
    source_path = str(source_binding["path"])
    source_workspace_id = str(source_binding["workspace_id"])

    mounted = resident_domain.add_resident_reference_workspace(
        created_resident_id,
        source_path,
        "sample_admin",
        workspace_id=source_workspace_id,
    )

    registry = resident_lineage.snapshot(record)
    derived_resident = next(
        item for item in registry["residents"]
        if item["resident_id"] == created_resident_id
    )
    continued = next(
        item for item in derived_resident["workspace_bindings"]
        if item["path"] == source_path
    )
    workspaces_markdown = (
        Path(record["workspace_path"])
        / "residents"
        / created_resident_id
        / "workspaces.md"
    ).read_text(encoding="utf-8")

    assert mounted["added"] is True
    assert continued["workspace_id"] == source_workspace_id
    assert source_path in workspaces_markdown
    assert source_workspace_id in workspaces_markdown
    assert continued["workspace_id"] != derived_resident["owned_workspace_id"]
    assert "backend_start_deferred" not in derived_resident
    assert "backend_start_gate" not in derived_resident
