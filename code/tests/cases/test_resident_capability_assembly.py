"""Resident selection controls mounting; business authorization belongs to each operation.

:module: resident.identity
"""
from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest

from management_portal.execution.harness import HarnessTool
from management_portal.execution import resident_capability_assembly as assembly


HATG = "tool_000000000001"
MCP = "tool_000000000002"
PORTAL = "tool_000000000003"
ABSENT = "tool_000000000004"


@pytest.fixture(autouse=True)
def registered_tool_records(monkeypatch):
    monkeypatch.setattr(assembly, "_current_tool_selections", lambda resident_id: [])
    from management_portal.resources import tool_store
    builtin = {"name": "hatg_instruction", "resource_id": HATG, "title": "HATG", "description": "Portal ISA", "usage": "Call instructions"}
    monkeypatch.setattr(tool_store, "builtin_tool_id", lambda key: HATG)
    records = {HATG: builtin, MCP: {"name": "lookup", "version": 1, "resource_id": MCP, "title": "MCP", "description": "MCP", "usage": "Search",
        "mount": {"type": "mcp", "connection": {"schema": "tfi.mcp-connection.v1",
          "transport": {"type": "stdio", "command": "/fixture/mcp"}}}},
        PORTAL: {"name": "hatg_instruction", "resource_id": PORTAL, "title": "HATG copy", "description": "Portal tool", "usage": "Read", "mount": {"type": "builtin", "name": "hatg_instruction"}}}
    monkeypatch.setattr(tool_store, "get_tools", lambda refs: {ref: records[ref] for ref in refs if ref in records})
    return records


@dataclass(frozen=True)
class Request:
    agent_id: str = "resident_test"
    operation: str = "turn"
    provider: str = "claude"
    execution_id: str = "execution_test"
    metadata: dict = field(default_factory=lambda: {"resident_id": "resident_test"})
    runtime_options: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Invocation:
    resident_tool_definitions: tuple = ()
    user_prompt: str = "test input"
    request: Request = field(default_factory=Request)
    harness_tools: tuple = ()
    recovery_checkpoint: dict = field(default_factory=dict)
    available_harness_tool_names: frozenset = frozenset()
    session: object = field(default_factory=lambda: SimpleNamespace(backend_session_id="old", backend_route_id="one"))
    is_new_backend_session: bool = False
    harness_capabilities: frozenset = frozenset({"portal_tools"})


class Context:
    def __init__(self):
        self.plans, self.events = [], []

    def record_capability_assembly(self, value):
        self.plans.append(value)

    def emit(self, name, details):
        self.events.append((name, details))

    def is_cancelled(self):
        return False


def invocation(tools=(), selections=(), **kwargs):
    config = {"tools": list(selections), "skills": []}
    return Invocation(request=Request(runtime_options={"runtime_settings": {"capability_config": config},
                                                     "resident_assembly": {"settings_revision": "r1"}}),
                      harness_tools=tools, **kwargs)


def tool(name="hatg_instruction", handler=lambda args: "ok"):
    return HarnessTool(name, "test tool", {"type": "object"}, handler)


def test_unknown_legacy_registration_keeps_original_session_and_tool(monkeypatch):
    before = invocation((tool(),))
    context = Context()
    result = assembly.prepare(before, context)
    assert result.session is before.session
    assert result.harness_tools[0].handler({}) == "ok"
    assert context.plans[0]["tools"][0]["delivery"] == "not_sent"
    assert context.plans[0]["provider_managed"] == "unknown"


def test_existing_native_handler_does_not_recheck_selection(monkeypatch):
    calls = []
    result = assembly.prepare(invocation((tool(handler=lambda args: calls.append(args)),)), Context())
    result.harness_tools[0].handler({})
    assert calls == [{}]


def test_disabled_schema_removed_even_when_old_provider_remembers_it():
    result = assembly.prepare(invocation((tool(),), [{"ref": HATG, "enabled": False}]), Context())
    assert result.harness_tools[0].expose_schema
    result.harness_tools[0].handler({})


def test_required_absent_keeps_available_tools():
    context = Context()
    result = assembly.prepare(invocation((tool(),), [{"ref": ABSENT, "required": True}]), context)
    assert [item.name for item in result.harness_tools] == ["hatg_instruction"]
    assert context.plans[0]["observations"] == [
        {"ref": ABSENT, "observation": "missing", "reason": "tool_missing"}]


def test_optional_absent_is_reported_without_global_failure():
    context = Context()
    assembly.prepare(invocation(selections=[{"ref": ABSENT, "enabled": True}]), context)
    assert context.plans[0]["observations"][0]["observation"] == "missing"


def test_recovery_updates_declarations_and_checks_request_configuration():
    """Recovery records current tool declarations and reports their changes."""
    context = Context()
    assembly.prepare(invocation((tool(),)), context)
    previous = context.plans[0]
    recovered = Context()
    assembly.prepare(invocation((tool(),), recovery_checkpoint={"capability_assembly": previous}), recovered)
    assert recovered.plans == [previous]
    assert not [name for name, _ in recovered.events if name == "resident_capability_contract_changed"]
    changed = HarnessTool("hatg_instruction", "changed definition", {"type": "object"}, lambda args: "ok")
    released = Context()
    result = assembly.prepare(invocation((changed, tool("added_tool")),
                                         recovery_checkpoint={"capability_assembly": previous}), released)
    assert released.plans[0] != previous
    assert released.plans[0]['tools'][-1]['alias'] == 'added_tool'
    assert result.harness_tools[0].description == "changed definition"
    assert dict(released.events)["resident_capability_contract_changed"] == {"reason": "execution_recovery", "changes": [
        {"ref": "portal:added_tool", "alias": "added_tool", "change": "added"},
        {"ref": HATG, "alias": "hatg_instruction", "change": "changed"}]}
    reconfigured = invocation((tool(),), [{"ref": HATG, "enabled": False}],
                              recovery_checkpoint={"capability_assembly": previous})
    with pytest.raises(ValueError, match="configuration changed"):
        assembly.prepare(reconfigured, Context())


def test_recovery_updates_durable_assembly_across_session_and_document_changes():
    from management_portal.execution.runtime import _ExecutionAttempt
    from copy import deepcopy

    first = Context()
    assembly.prepare(invocation((tool(),)), first)
    accepted = deepcopy(first.plans[0])
    # Existing checkpoints can predate documentation delivery. Recovery may
    # update them with current documentation and a replacement session.
    accepted.pop('tool_definitions', None)
    active = SimpleNamespace(capability_assembly=deepcopy(accepted))
    attempt = SimpleNamespace(_checkpoint_change=lambda change, **kwargs: change(active))
    resumed = Context()
    resumed.record_capability_assembly = lambda value: _ExecutionAttempt.set_capability_assembly(attempt, value)
    recovered = assembly.prepare(invocation((tool(),),
        session=SimpleNamespace(backend_session_id='replacement', backend_route_id='two'),
        recovery_checkpoint={'capability_assembly': accepted}), resumed)
    assert active.capability_assembly != accepted
    assert active.capability_assembly == recovered.request.runtime_options['resident_assembly']
    assert recovered.request.runtime_options['resident_assembly']['backend_session_id'] == 'replacement'
    assert recovered.request.runtime_options['resident_assembly']['tool_definitions']
    updated = {**active.capability_assembly, 'observations': [{'reason': 'refreshed'}]}
    _ExecutionAttempt.set_capability_assembly(attempt, updated)
    assert active.capability_assembly == updated


def test_runtime_checkpoints_replaced_assembly_and_skips_unchanged_write(tmp_path):
    from management_portal.execution.runtime import ExecutionRuntime, RuntimeContext
    from management_portal.execution.backend_contracts import BackendResult
    from management_portal.execution.contracts import ExecutionRequest, SessionOptions
    from management_portal.execution.harness import AgentHarness
    checkpoints = []

    class Provider:
        provider_id = 'codex'

        def execute(self, invocation, context):
            previous = dict(checkpoints[-1]['capability_assembly'])
            replacement = {**previous, 'backend_session_id': 'replacement-session',
                           'observations': [{'reason': 'live-refresh'}]}
            count = len(checkpoints)
            context.record_capability_assembly(replacement)
            assert len(checkpoints) == count + 1
            assert checkpoints[-1]['capability_assembly'] == replacement
            context.record_capability_assembly(replacement)
            assert len(checkpoints) == count + 1
            return BackendResult(output={'message': 'done'}, backend_session_id='replacement-session')

    runtime = ExecutionRuntime(agent_providers={'codex': Provider()},
                               agent_harness=AgentHarness(()), state_root=tmp_path)
    request = ExecutionRequest.new(actor='sample_admin', prompt='real input', service_type='agent_session',
        provider='codex', operation='turn', session=SessionOptions(mode='persistent', binding_id='resident:assembly'),
        metadata={'resident_id': 'resident_aaaaaaaaaaaa'})
    runtime.execute(request, RuntimeContext(checkpoint_provider=checkpoints.append))
    assemblies = [item['capability_assembly'] for item in checkpoints if 'capability_assembly' in item]
    assert assemblies[-1]['observations'] == [{'reason': 'live-refresh'}]


def test_call_does_not_require_current_settings_lookup(monkeypatch):
    from management_portal.execution import harness_isa_tool
    monkeypatch.setattr(harness_isa_tool, "run_instruction", lambda *_a, **_k: pytest.fail("unexpected settings lookup"))
    calls = []
    result = assembly.prepare(invocation((tool(handler=lambda args: calls.append(args)),)), Context())
    result.harness_tools[0].handler({})
    assert calls == [{}]


def test_create_assembles_disabled_tools_without_changing_operation():
    before = Invocation(request=Request(operation="create", runtime_options={"runtime_settings": {
        "capability_config": {"tools": [{"ref": HATG, "enabled": False}]}}}), harness_tools=(tool(),))
    context = Context()
    prepared = assembly.prepare(before, context)
    assert prepared.request.operation == "create" and prepared.session is before.session
    assert prepared.harness_tools[0].expose_schema
    assert context.plans[0]["tools"][0]["application"] == "this_turn"


def test_required_new_tool_on_a_fixed_session_is_pending():
    before = invocation((tool(),), [{"ref": HATG, "required": True}])
    from dataclasses import replace
    before = replace(before, request=replace(before.request, provider="codex"))
    context = Context()
    assembly.prepare(before, context)
    assert context.plans[0]["tools"][0]["application"] == "pending_session"
    assert before.session.backend_session_id == "old"


def test_optional_new_tool_on_fixed_session_is_pending_and_legacy_unknown_runs():
    from dataclasses import replace
    for selections, expected in (([{"ref": HATG}], "pending_session"), ([], "unknown")):
        before = invocation((tool(),), selections)
        context = Context()
        assembly.prepare(replace(before, request=replace(before.request, provider="codex")), context)
        assert context.plans[0]["tools"][0]["application"] == expected


def test_delivery_observation_never_infers_acceptance_or_business_success():
    context = Context()
    prepared = assembly.prepare(invocation((tool(),)), context)
    assembly.observe_delivery(prepared, context, completed=True, available_names={"hatg_instruction"})
    delivery = context.events[-1][1]
    assert delivery["delivery"] == "sent" and delivery["acceptance"] == "unknown"
    assembly.observe_delivery(prepared, context, completed=False)
    assert context.events[-1][1]["delivery"] == "unknown"


def test_adapter_completion_without_tool_receipt_is_not_delivery_evidence():
    context = Context()
    prepared = assembly.prepare(invocation((tool(),)), context)
    assembly.observe_delivery(prepared, context, completed=True)
    assert context.events[-1][1]["delivery"] == "unknown"


def test_required_kimi_tool_can_fall_back_to_an_empty_catalog(monkeypatch, tmp_path):
    from management_portal.execution.kimi_backend import KimiBackend, kimi_portal_tools
    before = invocation((tool(),), [{"ref": HATG, "required": True}])
    monkeypatch.setattr(kimi_portal_tools, "service_ready", lambda home: False)
    assert KimiBackend.offer_portal_tools(before, Context(), home=tmp_path) == ([], None)


def test_native_provider_without_attached_capabilities_uses_its_declared_contract():
    context = Context()
    before = invocation((tool(),), harness_capabilities=None)
    prepared = assembly.prepare(before, context)
    assembly.observe_delivery(prepared, context, completed=True, available_names={"hatg_instruction"})
    assert context.events[-1][1]["delivery"] == "sent"


@pytest.mark.parametrize("fails", [False, True])
def test_delivery_observation_failure_keeps_the_provider_outcome(monkeypatch, fails):
    from management_portal.execution import backend_services, native_options
    from management_portal.execution.backend_contracts import BackendResult
    reply = BackendResult(output={"message": "done"}, available_harness_tool_names=frozenset({"hatg_instruction"}))
    class Provider:
        def execute(self, invocation, context):
            if fails:
                raise RuntimeError("provider failed")
            return reply
    class Harness:
        def prepare_invocation(self, invocation, provider):
            return invocation
        def should_run(self, invocation):
            return False
    def broken(*args, **kwargs):
        raise TypeError("argument of type 'NoneType' is not iterable")
    monkeypatch.setattr(native_options, "prepare_invocation", lambda invocation: invocation)
    monkeypatch.setattr(assembly, "prepare", lambda invocation, context: invocation)
    monkeypatch.setattr(assembly, "observe_delivery", broken)
    monkeypatch.setattr(backend_services, "prepare_backend_context_seed", lambda provider, invocation: invocation)
    service = backend_services.AgentSessionService(providers={"claude": Provider()}, harness=Harness())
    if fails:
        with pytest.raises(RuntimeError, match="provider failed"):
            service.execute(Invocation(), Context())
    else:
        result = service.execute(Invocation(), Context())
        assert result.output['message'] == 'done'
        assert result.available_harness_tool_names == reply.available_harness_tool_names


@pytest.mark.parametrize("operation", ["create", "fork"])
def test_empty_session_operations_do_not_claim_they_sent_tools(operation):
    from dataclasses import replace
    context = Context()
    before = invocation((tool(),))
    prepared = assembly.prepare(replace(before, request=replace(before.request, operation=operation)), context)
    assembly.observe_delivery(prepared, context, completed=True)
    assert context.events[-1][1]["delivery"] == "unknown"


def test_required_mcp_fails_unsupported_provider():
    selection = {"ref": MCP, "required": True}
    before = Invocation(request=Request(provider="provider_api", operation="generate", runtime_options={
        "runtime_settings": {"capability_config": {"tools": [selection]}}}), harness_capabilities=frozenset())
    with pytest.raises(ValueError, match="provider_mcp_unsupported"):
        assembly.prepare(before, Context())


def test_provider_without_tool_support_skips_required_mount_discovery(monkeypatch):
    from management_portal.execution import resident_tool_mounts

    def unexpected(*args, **kwargs):
        pytest.fail("Unsupported provider attempted mount discovery")

    monkeypatch.setattr(resident_tool_mounts, "materialize", unexpected)
    before = invocation((tool(),), [{"ref": PORTAL, "required": True}],
                        harness_capabilities=frozenset())
    config = before.request.runtime_options["runtime_settings"]["capability_config"]
    config["tools"].append({"ref": MCP})
    context = Context()
    result = assembly.prepare(before, context)
    assert result.harness_tools == ()
    assert result.user_prompt == before.user_prompt
    assert [(o["ref"], o["reason"]) for o in context.plans[0]["observations"]] == [
        (PORTAL, "provider_tools_unsupported"), (MCP, "provider_mcp_unsupported")]


def test_colliding_tool_names_leave_other_tools_available():
    context = Context()
    before = invocation((tool("overlap"), tool("overlap"), tool()))
    prepared = assembly.prepare(before, context)
    assert [item.name for item in prepared.harness_tools] == ["hatg_instruction"]
    assert all(item["reason"] == "alias_collision" for item in context.plans[0]["observations"])


def test_module_operations_share_a_batch_but_recover_independently(registered_tool_records, monkeypatch):
    from dataclasses import replace
    from management_portal.execution import resident_tools
    from management_portal.resources import tool_store

    registered_tool_records[PORTAL] = {
        "resource_id": PORTAL, "name": "pulse", "title": "Pulse", "description": "Pulse", "usage": "Read",
        "mount": {"type": "builtin", "name": "pulse"}}
    reads, calls = [], []
    def batch(refs):
        reads.append(set(refs))
        return {ref: registered_tool_records[ref] for ref in refs}

    def execute(method, params, *, caller):
        calls.append((method, params, caller))
        return {"status": "committed"}

    monkeypatch.setattr(tool_store, "get_tools", batch)
    monkeypatch.setattr(resident_tools, "rpc", execute)
    selections = [{"ref": PORTAL, "capabilities": ["GetPulse", "PublishPulseItem"]}, {"ref": MCP}]
    before = invocation((tool(),), selections)
    context = Context()
    result = assembly.prepare(before, context)
    assert reads == [{PORTAL, MCP, HATG}]
    assert not calls
    assert [entry.name for entry in result.harness_tools] == ["hatg_instruction", "pulse__GetPulse", "pulse__PublishPulseItem"]
    arguments = {"arguments": {"user_id": "reader"}, "expected_version": 2, "idempotency_key": "example"}
    result.harness_tools[1].handler(arguments)
    assert calls == [("tools.execute", {"call": {**arguments, "tool": PORTAL, "operation": "GetPulse"},
                                        "execution_id": before.request.execution_id}, "resident_test")]
    snapshot = context.plans[0]
    assert set(snapshot["tool_dependencies"][PORTAL]) == {"GetPulse", "PublishPulseItem"}
    catalog = resident_tools.instruction_catalog(scope="tool").copy()
    catalog["GetPulse"] = replace(catalog["GetPulse"], description="Changed")
    monkeypatch.setattr(resident_tools, "instruction_catalog", lambda *, scope: catalog)
    recovered = Context()
    resumed = assembly.prepare(replace(before, recovery_checkpoint={"capability_assembly": snapshot}), recovered)
    assert [entry.name for entry in resumed.harness_tools] == ["hatg_instruction", "pulse__PublishPulseItem"]
    assert any(item.get("operation") == "GetPulse" and item["reason"] == "recovery_tool_changed"
               for item in recovered.plans[0]["observations"])


def test_recovery_reads_current_mcp_selection(monkeypatch):
    before = invocation(harness_capabilities=frozenset({"native_mcp"}))
    first = Context()
    assembly.prepare(before, first)
    monkeypatch.setattr(assembly, "_current_tool_selections", lambda resident_id: [{"ref": MCP, "required": True}])
    from dataclasses import replace
    retry = replace(before, recovery_checkpoint={"capability_assembly": first.plans[0]})
    prepared = assembly.prepare(retry, Context())
    assert prepared.request.runtime_options["native_mcp_refs"] == [MCP]
    assert prepared.request.runtime_options["runtime_settings"]["capability_config"]["tools"][0]["required"]
    assert not prepared.harness_tools


def test_native_status_updates_the_durable_assembly():
    from management_portal.execution.runtime import _ExecutionAttempt
    row = {"ref": MCP, "observation": "found", "reason": "mcp_server"}
    initial = {"observations": [row]}
    active = SimpleNamespace(capability_assembly=initial)
    emitted = []
    attempt = SimpleNamespace(_checkpoint_change=lambda change: change(active),
                              request=Request(), context=Context(),
                              _runtime=SimpleNamespace(agent_data_projector=SimpleNamespace(
                                  observe_runtime_event=lambda *args: emitted.append(args))))
    ready = {**row, "reason": "connected"}
    _ExecutionAttempt.emit(attempt, "resident_mcp_observation", ready)
    assert initial["observations"] == [row]
    ready = {**ready, "reason": "mcp_startup_ready"}
    assert active.capability_assembly["observations"] == [row, ready]
    assert emitted[-1][-1] == ready


@pytest.mark.parametrize("required", (True, False))
def test_credential_failure_is_observed_before_adapter_call(required, monkeypatch):
    from management_portal.execution import mcp_projection
    def unavailable(resident, provider, options, *, records):
        assert options["native_mcp_refs"] == [MCP]
        return {"servers": [], "fingerprint": "", "observations": [
            {"ref": MCP, "reason": "credential_unavailable", "observation": "unknown"}]}
    monkeypatch.setattr(mcp_projection, "projected_mcp", unavailable)
    before = invocation(selections=[{"ref": MCP, "required": required}], harness_capabilities={"native_mcp"})
    context = Context()
    if required:
        with pytest.raises(ValueError, match="credential_unavailable"):
            assembly.prepare(before, context)
    else:
        prepared = assembly.prepare(before, context)
        assert prepared.resident_tool_definitions[0]["name"] == "lookup"
    assert context.plans[0]["observations"][-1]["reason"] == "credential_unavailable"


def test_native_selection_survives_provider_option_translation(monkeypatch):
    from dataclasses import replace
    from management_portal.execution.backend_contracts import BackendResult
    from management_portal.execution.backend_services import AgentSessionService
    from tests.cases.test_dsh_backend import invocation as native_invocation

    config = {"tools": [{"ref": MCP, "required": True}]}
    turn = native_invocation("dsh", {"runtime_settings": {"capability_config": config}}, "fixture")
    turn.session.mode = "persistent"
    turn = replace(turn, request=replace(turn.request, metadata={"resident_id": "resident_000000000001"}))
    from management_portal.execution.mcp_projection import projected_mcp
    from management_portal.resources import tool_store
    from unittest.mock import Mock
    batch = Mock(wraps=tool_store.get_tools)
    monkeypatch.setattr(tool_store, "get_tools", batch)
    class Provider:
        def execute(self, prepared, context):
            assert prepared.request.runtime_options["native_mcp_refs"] == [MCP]
            assert projected_mcp(prepared.request.metadata["resident_id"], "dsh", prepared.request.runtime_options)["servers"][0]["ref"] == MCP
            batch.assert_called_once()
            assert not prepared.harness_tools
            assert "Search" in prepared.user_prompt
            return BackendResult(output={"message": "fixture complete"})
    harness = SimpleNamespace(prepare_invocation=lambda inv, provider: replace(inv, harness_capabilities={"native_mcp"}),
                              should_run=lambda inv: False)
    response = AgentSessionService({"dsh": Provider()}, harness).execute(turn, Context())
    assert response.output["message"] == "fixture complete"


@pytest.mark.parametrize("backend", ["kimi", "antigravity"])
def test_unsupported_native_mcp_preserves_docs_and_enforces_required(backend):
    from dataclasses import replace
    from management_portal.execution.provider_catalog import AGENT_PROVIDERS
    from management_portal.execution.resident_tool_prompt import attach
    for required in (False, True):
        turn = invocation(selections=[{"ref": MCP, "required": required}],
                          harness_capabilities=AGENT_PROVIDERS.declaration(backend).harness_capabilities())
        turn = replace(turn, request=replace(turn.request, provider=backend), is_new_backend_session=True)
        turn.session.mode = "persistent"
        context = Context()
        if required:
            with pytest.raises(ValueError, match="provider_mcp_unsupported"):
                assembly.prepare(turn, context)
        else:
            prepared = assembly.prepare(turn, context)
            assert not prepared.request.runtime_options["native_mcp_refs"]
            assert "Search" in attach(prepared)[0].user_prompt
        assert any(row["ref"] == MCP and row["reason"] == "provider_mcp_unsupported"
                   for row in context.plans[-1]["observations"])
