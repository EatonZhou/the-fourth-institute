"""Resident selection controls mounting; business authorization belongs to each operation."""
from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest

from management_portal.execution.harness import HarnessTool
from management_portal.execution import resident_capability_assembly as assembly
from tests.cases.test_resident_mcp import mcp, connection, resources  # noqa: F401


HATG = "tool_000000000001"
MCP = "tool_000000000002"
PORTAL = "tool_000000000003"
ABSENT = "tool_000000000004"


@pytest.fixture(autouse=True)
def registered_tool_records(monkeypatch):
    from management_portal.resources import tool_store
    from management_portal.execution import resident_tool_mounts
    builtin = {"resource_id": HATG, "title": "HATG", "description": "Portal ISA", "usage": "Call instructions"}
    monkeypatch.setattr(tool_store, "get_tool_by_key", lambda key: builtin)
    records = {MCP: {"resource_id": MCP, "title": "MCP", "description": "MCP", "usage": "Search",
        "mount": {"type": "mcp", "connection": {"schema": "tfi.mcp-connection.v1",
          "protocol_version": "2025-06-18", "transport": {"type": "stdio", "command": "/fixture/mcp"}}}},
        PORTAL: {"resource_id": PORTAL, "title": "HATG copy", "description": "Portal tool", "usage": "Read", "mount": {"type": "portal", "name": "hatg_instruction"}}}
    monkeypatch.setattr(resident_tool_mounts, "read_tool", lambda ref, caller: records[ref])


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


def test_tool_record_mcp_assembly_keeps_identity_and_recovery_budget(mcp, resources, connection, monkeypatch):
    import json
    from management_portal.execution import resident_tool_mounts
    docs, _ = resources
    ref = "tool_123456789abc"
    docs[ref] = {"resource_id": ref, "resource_type": "tool", "title": "Echo",
                 "description": "Echo", "usage": "Supply value",
                 "mount": {"type": "mcp", "connection": connection[0]}}
    monkeypatch.setattr(resident_tool_mounts, "read_tool", lambda ref, caller: docs[ref])
    config = {"tools": [{"ref": ref, "capabilities": ["echo"]}]}
    before = invocation(selections=config["tools"])
    context = Context()
    prepared = assembly.prepare(before, context)
    assert len(prepared.harness_tools) == 1
    assert prepared.harness_tools[0].expose_schema
    assert json.loads(prepared.harness_tools[0].handler({"value": "mounted"}))["content"][0]["text"] == "mounted"
    accepted = context.plans[0]
    assert accepted["tool_definitions"][0]["resource_id"] == ref
    assert accepted["mcp_dependencies"][ref]["tools"]["echo"]
    docs[ref]["mount"]["connection"]["timeout_seconds"] = 2
    recovered = Context()
    resumed = assembly.prepare(invocation(selections=config["tools"],
        recovery_checkpoint={"capability_assembly": accepted}), recovered)
    assert not resumed.harness_tools
    assert recovered.plans[0]["observations"][0]["reason"] == "recovery_connection_changed"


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


def test_mcp_assembly_passes_cancel_and_selection_only_controls_mount(monkeypatch):
    from management_portal.execution import resident_mcp
    from dataclasses import replace
    calls = []
    mcp_tool = replace(tool("mcp_search", lambda args: calls.append(args)),
                       capability_ref=MCP, connection_ref=MCP, local_name="search")
    context = Context()
    def materialize(selections, **kwargs):
        assert kwargs["is_cancelled"] == context.is_cancelled
        return (mcp_tool,), []
    monkeypatch.setattr(resident_mcp, "materialize_mcp_tools", materialize)
    config = {"tools": [{"ref": MCP, "capabilities": ["search"]}]}
    before = Invocation(request=Request(runtime_options={"runtime_settings": {"capability_config": config}}))
    result = assembly.prepare(before, context)
    result.harness_tools[0].handler({})
    assert calls == [{}]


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


def test_required_mcp_uses_native_capabilities_without_an_attached_override(monkeypatch):
    from dataclasses import replace
    from management_portal.execution import resident_mcp
    native = replace(tool("mcp_lookup"), capability_ref=MCP,
                     connection_ref=MCP, local_name="lookup")
    calls = []
    def materialize(selected, **kwargs):
        calls.append(selected)
        return (native,), []
    monkeypatch.setattr(resident_mcp, "materialize_mcp_tools", materialize)
    before = Invocation(harness_capabilities=None, request=Request(runtime_options={
        "runtime_settings": {"capability_config": {"tools": [
            {"ref": MCP, "capabilities": ["lookup"], "required": True}]}}}))
    result = assembly.prepare(before, Context())
    assert len(calls) == 1 and result.harness_tools[0].name == "mcp_lookup"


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


def test_recovery_passes_frozen_mcp_dependencies_before_discovery(monkeypatch):
    from management_portal.execution import resident_mcp
    from dataclasses import replace
    native = replace(tool("mcp_search"), capability_ref=MCP,
                     connection_ref=MCP, local_name="search")
    observed = [{"ref": MCP, "local_name": "search", "observation": "found",
                 "connection_digest": "a" * 64, "tool_digest": "b" * 64}]
    received = []
    def materialize(selections, **kwargs):
        received.append(kwargs.get("expected_dependencies"))
        return (native,), observed
    monkeypatch.setattr(resident_mcp, "materialize_mcp_tools", materialize)
    before = Invocation(request=Request(runtime_options={"runtime_settings": {"capability_config": {
        "tools": [{"ref": MCP, "capabilities": ["search"]}]}}}))
    context = Context()
    assembly.prepare(before, context)
    snapshot = context.plans[-1]
    assembly.prepare(replace(before, recovery_checkpoint={"capability_assembly": snapshot}), Context())
    assert received == [None, {MCP: {"connection_digest": "a" * 64, "tools": {"search": "b" * 64}}}]


@pytest.mark.parametrize("selection", [{"ref": MCP, "required": True},
                                      {"ref": MCP, "required": True, "capabilities": []}])
def test_unselected_mcp_is_not_a_required_provider_capability(selection):
    before = Invocation(request=Request(provider="provider_api", operation="generate", runtime_options={
        "runtime_settings": {"capability_config": {"tools": [selection]}}}), harness_capabilities=frozenset())
    assert assembly.prepare(before, Context()).harness_tools == ()


def test_actual_mcp_assembly_recovers_same_definition_and_refuses_new_endpoint(mcp, connection, resources, monkeypatch):
    from copy import deepcopy
    from dataclasses import replace
    from tests.cases.test_resident_mcp import REF, messages, select
    docs, reads = resources
    doc, log = connection
    docs[REF] = doc
    from management_portal.execution import resident_tool_mounts
    monkeypatch.setattr(resident_tool_mounts, "read_tool", lambda ref, caller: __import__("json").loads(mcp._read(ref, caller)))
    before = Invocation(request=Request(runtime_options={"runtime_settings": {"capability_config": {"tools": [{"ref": REF, "capabilities": ["echo"]}]}}}))
    context = Context()
    assembly.prepare(before, context)
    snapshot = context.plans[-1]
    assert len(snapshot["mcp_dependencies"][REF]["tools"]["echo"]) == 64
    recovering = replace(before, recovery_checkpoint={"capability_assembly": snapshot})
    assert assembly.prepare(recovering, Context()).harness_tools
    docs[REF] = deepcopy(doc)
    docs[REF]["transport"]["args"][1] = str(log.parent / "new-endpoint.jsonl")
    resumed = Context()
    assert assembly.prepare(recovering, resumed).harness_tools == ()
    assert resumed.plans[0]["observations"][0]["reason"] == "recovery_connection_changed"
    assert not (log.parent / "new-endpoint.jsonl.pid").exists()
    assert all(message.get("method") != "tools/call" for message in messages(log))
    assert all(actor == "resident_test" for _, actor in reads)


def test_provider_without_tool_support_skips_required_mount_discovery(monkeypatch):
    from management_portal.execution import resident_mcp, resident_application_tools

    def unexpected(*args, **kwargs):
        pytest.fail("Unsupported provider attempted mount discovery")

    monkeypatch.setattr(resident_mcp, "materialize_mcp_tools", unexpected)
    monkeypatch.setattr(resident_application_tools, "materialize", unexpected)
    before = invocation((tool(),), [{"ref": PORTAL, "required": True}],
                        harness_capabilities=frozenset())
    config = before.request.runtime_options["runtime_settings"]["capability_config"]
    config["tools"].append({"ref": MCP, "required": True, "capabilities": ["echo"]})
    context = Context()
    result = assembly.prepare(before, context)
    assert result.harness_tools == ()
    assert result.user_prompt == before.user_prompt
    assert [(o["ref"], o["reason"]) for o in context.plans[0]["observations"]] == [
        (PORTAL, "provider_tools_unsupported"), (MCP, "provider_tools_unsupported")]


def test_colliding_tool_names_leave_other_tools_available():
    context = Context()
    before = invocation((tool("overlap"), tool("overlap"), tool()))
    prepared = assembly.prepare(before, context)
    assert [item.name for item in prepared.harness_tools] == ["hatg_instruction"]
    assert all(item["reason"] == "alias_collision" for item in context.plans[0]["observations"])
