"""Resident registration, recovery and execution own an independent empty main trace.

:design: decision_d19b9909a674, decision_b1ab45c4b3ec


:module: resident.identity
"""
from tests.support import society_publication_test_support as pub
from types import SimpleNamespace

import pytest

from management_common.projection_receipts import CommittedProjectionError
from management_portal.execution.agent_data.data_store import get_agent_data_store
from management_portal.society_service.lineage import resident_nodes as lineage_resident_nodes; from management_portal.society_service import principal_hierarchy_domain; from management_portal.society_service.resident import catalog as resident_catalog, domain as resident_domain, execution_domain as resident_execution_domain, domain_common as resident_domain_common, registration_domain as resident_registration_domain, record_domain as resident_record_domain, execution_engine_domain as resident_execution_engine_domain
from management_portal.society_service.resident.resource_projection import ResidentResourcePublisher
from tests.support.resident_creation_test_support import _new_session_payload, future_creation_store


def assert_main_trace(resident_id):
    store = get_agent_data_store()
    agent = store.agent(resident_id)
    assert agent["agent_id"] == resident_id
    assert agent["sequence_kind"] == "agent_trace"
    assert agent["parent_agent_id"] is None
    assert store.read_sequence(agent["trace_sequence_id"])["sequence_id"] == agent["trace_sequence_id"]
    return agent


def test_main_agent_check_rejects_provider_child_identity(tmp_path, monkeypatch, request):
    """主 Agent 检查拒绝子 agent trace 的身份，且不改动该子 agent

    :design-point:"""
    from tests.support.execution_layer_test_support import bind_test_execution_owner
    bind_test_execution_owner(tmp_path, monkeypatch, request)
    agent_data = get_agent_data_store()
    parent_id = resident_domain_common.new_resident_id()
    child_id = resident_domain_common.new_resident_id()
    agent_data.ensure_agent(parent_id)
    child = agent_data.ensure_agent(child_id, sequence_kind="subagent_trace", parent_agent_id=parent_id)
    with pytest.raises(ValueError, match="trace purpose or parent"):
        resident_catalog.ensure_resident_agent({"resident_id": child_id})
    assert agent_data.agent(child_id) == child


@pytest.mark.parametrize("entry", ["ordinary", "personal", "project"])
def test_registration_candidate_uses_only_declared_storage_fields(future_creation_store, monkeypatch, entry):
    """普通、个人与 Project Resident 的注册候选记录只含声明的存储字段

    :design-point:"""
    from management_portal.society_service.resident import runtime_domain as resident_runtime_domain
    from management_portal.society_service.resident.storage import validate_record_fields

    class CandidateValidated(Exception):
        pass

    captured = []
    def capture(record, payload, actor, now):
        validate_record_fields(record)
        deleted = {
            "mode", "protocol_version", "record_type", "provider_profile", "memory_path",
            "watchboard_scope", "resident_identity_injection_enabled", "lineage_membership",
        }
        assert not set(record) & deleted
        if entry == "personal":
            assert record["personal_owner_id"] == actor
        captured.append(record)
        raise CandidateValidated()

    monkeypatch.setattr(resident_runtime_domain, "resident_runtime_settings_from_register_payload", capture)
    with pytest.raises(CandidateValidated):
        if entry == "personal":
            resident_registration_domain.register_resident_and_lineage({
                "title": "Personal candidate", "backend": "codex",
            }, "newcomer", personal_owner="newcomer")
        else:
            payload = _new_session_payload("Strict candidate")
            resident_registration_domain.register_resident_and_lineage(
                payload, "sample_admin", project_principal=entry == "project",
            )
    assert len(captured) == 1


@pytest.mark.parametrize("entry", ["ordinary", "member", "fork", "personal", "project"])
def test_first_execution_establishes_an_independent_trace(future_creation_store, monkeypatch, entry):
    """各种方式创建的 Resident 都有独立的空主 trace，重复检查不新建

    :design-point:"""
    payload = _new_session_payload("Empty main trace")
    if entry in {"member", "fork"}:
        parent = resident_domain.register_resident(_new_session_payload("Parent"), "sample_admin")
        if entry == "member":
            created = lineage_resident_nodes.create_lineage_resident(parent["lineage_id"], payload, "sample_admin")["resident"]
        else:
            created = resident_domain.create_resident_full_context_fork(parent["resident_id"], "sample_admin", defer_backend_start=True)
    elif entry == "personal":
        created = principal_hierarchy_domain.ensure_personal_ama("newcomer", "newcomer")
    elif entry == "project":
        created, _ = resident_registration_domain.register_resident_and_lineage(payload, "sample_admin", project_principal=True)
    else:
        created = resident_domain.register_resident(payload, "sample_admin")
    resident_id = created["resident_id"]
    record = resident_catalog.get_catalog().get(resident_id)
    store = get_agent_data_store()
    # A Fork may materialize inherited history. A plain registration is lazy.
    if entry != "fork":
        assert not store.agent(resident_id)
    resident_catalog.ensure_resident_agent(record)
    before = assert_main_trace(resident_id)
    resident_catalog.ensure_resident_agent(record)
    assert assert_main_trace(resident_id)["trace_sequence_id"] == before["trace_sequence_id"]


@pytest.mark.parametrize("entry", ["execution", "delivery"])
def test_execution_does_not_dispatch_when_agent_check_fails(future_creation_store, monkeypatch, entry):
    """Agent 检查失败时 Resident 执行与投递都不派发

    :design-point:"""
    record = resident_domain.register_resident(_new_session_payload("Dispatch blocked"), "sample_admin")
    monkeypatch.setattr(resident_catalog, "ensure_resident_agent", lambda *a, **k: (_ for _ in ()).throw(OSError("Agent offline")))
    forbidden = lambda *a, **k: pytest.fail("Dispatched before Agent check")
    with pytest.raises(OSError, match="Agent offline"):
        if entry == "execution":
            resident_execution_engine_domain.bind_or_resume_resident_execution(SimpleNamespace(submit=forbidden, resume=forbidden), object(), record, {})
        else:
            monkeypatch.setattr(resident_execution_domain.resident_execution_provider, "provider_for", forbidden)
            resident_execution_domain.send_to_resident_backend(record, {})


