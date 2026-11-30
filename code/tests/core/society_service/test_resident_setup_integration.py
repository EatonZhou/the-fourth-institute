"""Formal settings, durable input and actual tool execution use one intent.

:module: resident.identity
"""
import pytest

from management_portal.execution.resident import capability_assembly as assembly
from management_portal.resources import tool_store
from management_portal.society_service.resident import execution_domain as execution
from management_portal.society_service.resident import execution_engine_domain as resident_execution_engine_domain, execution_work as resident_execution_work, runtime_domain as resident_runtime_domain
from management_portal.society_service.errors import LineageConflictError
from management_portal.society_service.isa import residents
from tests.support.prompt_injection_test_support import _invocation
from tests.support.resident_execution_test_support import resident_record  # noqa: F401
from tests.support.resident_capability_assembly_test_support import Context, Invocation, Request


@pytest.fixture
def configured_mcp_tool(monkeypatch):
    ref = "tool_000000000071"
    record = tool_store.register_tool({"name": "fixture_mcp", "title": "Fixture MCP", "description": "Look up records",
        "usage": "Look up a record", "mount": {"type": "mcp", "connection": {
            "transport": {"type": "stdio", "command": "/fixture/mcp"}}}},
        resource_id=ref, actor="CASE-A")
    return record["resource_id"]


def test_isa_settings_cas_and_disable_updates_next_mcp_projection(
    resident_record, monkeypatch, configured_mcp_tool,
):
    rid = resident_record["resident_id"]
    read = residents.get_resident_settings(_invocation("GetResidentSettings", resident_id=rid))
    selection = {"ref": configured_mcp_tool, "enabled": True}
    enabled = residents.update_resident_settings(_invocation("UpdateResidentSettings", resident_id=rid,
        expected_revision=read["settings_revision"], changes={"capability_config": {"tools": [selection]}}))
    native = Invocation(harness_capabilities=frozenset({"native_mcp"}), request=Request(
        metadata={"resident_id": rid}, runtime_options={"runtime_settings": enabled["settings"]}))
    prepared = assembly.prepare(native, Context())
    assert not prepared.harness_tools
    assert prepared.request.runtime_options["native_mcp_refs"] == [configured_mcp_tool]
    change = {"capability_config": {"tools": [{**selection, "enabled": False}]}}
    saved = residents.update_resident_settings(_invocation("UpdateResidentSettings", resident_id=rid,
        expected_revision=enabled["settings_revision"], changes=change))
    assert saved["application"]["settings_revision"] == saved["settings_revision"]
    assert not saved["settings"]["capability_config"]["tools"][0]["enabled"]
    from dataclasses import replace
    after = replace(native, request=replace(native.request, runtime_options={"runtime_settings": saved["settings"]}))
    assert not assembly.prepare(after, Context()).request.runtime_options["native_mcp_refs"]
    with pytest.raises(LineageConflictError):
        residents.update_resident_settings(_invocation("UpdateResidentSettings", resident_id=rid,
            expected_revision=enabled["settings_revision"], changes=change))


def test_saved_request_carries_one_revision_and_prompt_provenance_after_settings_change(resident_record):
    rid = resident_record["resident_id"]
    job = {"execution_id": "execution-" + "7" * 24, "actor": "CASE-A", "message": "hello",
           "actual_sent_prompt": "hello", "prompt_cwd": str(resident_record["default_cwd"]), "queue": []}
    resident_execution_work.write(resident_record, job)
    first = resident_execution_engine_domain.durable_resident_execution_request(resident_record, job,
        lambda: execution._build_resident_execution_request(resident_record, job))
    snapshot = first.runtime_options["resident_assembly"]
    current = residents.get_resident_settings(_invocation("GetResidentSettings", resident_id=rid))
    # The assembly digest covers executable settings; the formal settings CAS
    # revision additionally covers the Society reporting policy.
    owner_settings = execution.read_resident_runtime_settings(rid, "CASE-A")
    assert snapshot["settings_revision"] == owner_settings["settings_revision"]
    public_settings = dict(current["settings"])
    public_settings.pop("reporting", None)
    stored_settings = dict(owner_settings["runtime_settings"])
    # Public settings expand the absent configuration to empty selections.
    stored_settings.setdefault("capability_config", {"tools": [], "skills": []})
    assert stored_settings == public_settings
    assert snapshot["prompt_parts"]
    assert all(part["content_digest"] and part["content_location"]["execution_id"] == first.execution_id
               for part in snapshot["prompt_parts"])
    execution.change_resident_runtime_settings(rid, "CASE-A", {"prompt_injection": {"preset": "pure"}})
    def forbidden():
        pytest.fail("recovery must not reassemble from changed settings")
    recovered = resident_execution_engine_domain.durable_resident_execution_request(resident_record, resident_execution_work.read(resident_record), forbidden)
    assert recovered.to_payload() == first.to_payload()


def test_api_unsupported_required_tool_records_mount_failure(configured_mcp_tool):
    request = Request(operation="generate", provider="provider_api", runtime_options={"runtime_settings": {
        "capability_config": {"tools": [{"ref": configured_mcp_tool, "enabled": True, "required": True}]}}})
    context = Context()
    with pytest.raises(ValueError, match="provider_mcp_unsupported"):
        assembly.prepare(Invocation(request=request, harness_capabilities=frozenset()), context)
    assert context.plans[0]["observations"][0]["reason"] == "provider_mcp_unsupported"


def test_formal_switch_handler_and_query_share_actual_binding(monkeypatch, isolated_portal_case):
    from tests.support.session_restart_test_support import _restart_domain
    from management_portal.society_service.resident import domain as resident_domain, restart_domain as resident_restart_domain
    with isolated_portal_case():
        record, operations, saved = _restart_domain(monkeypatch)
        monkeypatch.setattr(resident_domain, "restart_resident_session", resident_restart_domain.restart_resident_session)
        result = residents.restart_session(_invocation("RestartSession", resident_id=record["resident_id"],
            provider="codex", account_id="zero", operation="switch_account", context_strategy="preserve"))
        assert result["no_op"] and result["context_result"] == "unchanged"
        assert result["actual_binding"]["backend_session_id"] == "session_old"
        assert not operations and not saved
        current = {"provider_session_ref": "current-ref", "backend_session_id": "current-thread"}
        monkeypatch.setattr(resident_domain, "get_resident_session_restart", lambda *_: {
            "actual_binding": current, "restart": {"restart_id": "restart-old", "status": "failed",
            "source": {"provider_session_ref": "old-ref"}, "context_result": "unchanged", "operation": "switch_account"}})
        observed = residents.get_session_restart(_invocation("GetSessionRestart", resident_id=record["resident_id"]))
        assert observed["actual_binding"] == current
        assert observed["operation_id"] == "restart-old" and observed["operation"] == "switch_account"


def test_execution_checkpoint_freezes_assembly_before_the_provider_runs(tmp_path, registered_portal_tools):
    from management_portal.execution.runtime import ExecutionRuntime, RuntimeContext
    from management_portal.execution.backend_contracts import BackendResult
    from management_portal.execution.contracts import ExecutionRequest, SessionOptions
    from management_portal.execution.harness.core import AgentHarness
    checkpoints, observations = [], []
    class Provider:
        provider_id = "codex"
        def execute(self, invocation, context):
            assert checkpoints[-1]["capability_assembly"]["settings_revision"] == "saved-revision"
            observations.append(invocation.request.runtime_options["resident_assembly"])
            context.set_interrupt_target("test-thread", "test-turn", "one")
            return BackendResult(output={"message": "done"}, backend_session_id="test-thread", backend_route_id="one")
        def interrupt(self, **kwargs):
            return True
    runtime = ExecutionRuntime(agent_providers={"codex": Provider()}, agent_harness=AgentHarness(()), state_root=tmp_path)
    request = ExecutionRequest.new(actor="sample_admin", prompt="real input", service_type="agent_session",
        provider="codex", operation="turn", session=SessionOptions(mode="persistent", binding_id="resident:assembly"),
        metadata={"resident_id": "resident_aaaaaaaaaaaa"},
        runtime_options={"resident_assembly": {"settings_revision": "saved-revision"}})
    runtime.execute(request, RuntimeContext(checkpoint_provider=checkpoints.append))
    assert observations[0]["execution_id"] == request.execution_id
    assembly_checkpoints = [c for c in checkpoints if "capability_assembly" in c]
    snapshot = assembly_checkpoints[-1]["capability_assembly"]
    assert all(c["capability_assembly"] == snapshot for c in checkpoints if "capability_assembly" in c)
    assert assembly_checkpoints[-1]["turn_id"] == "test-turn"
