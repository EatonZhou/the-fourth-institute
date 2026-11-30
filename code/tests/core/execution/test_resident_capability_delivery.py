"""Actual offered Kimi catalog, required capabilities, and delivery evidence.

The service, assembly, Kimi execute/offer, and native tool serializer are real.
Account/network/catalog publication and the model client stay isolated.


:module: resident.identity
"""
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from management_portal.execution import backend_contracts, backend_services, resident_tools; from management_portal.execution.providers.kimi import backend as kimi_backend; from management_portal.execution.native import harness_tools as native_harness_tools, options as native_options
from management_portal.execution.resident import capability_assembly as assembly
from management_portal.execution.contracts import ExecutionRecoveryDeferred, ExecutionRequest
from management_portal.execution.harness.core import HarnessTool
from management_portal.execution.session.manager import RuntimeSession
from management_portal.execution.native.transport import NativeAgentDetached
from management_portal.resources import tool_store


HATG_REF = "tool_000000000001"
REF = "tool_000000000002"
BUILTIN = HarnessTool("hatg_instruction", "Portal instruction", {"type": "object"}, lambda _: "ok")


class NoHarnessLoop:
    def prepare_invocation(self, invocation, provider):
        return invocation

    def should_run(self, invocation):
        return False


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    events, model_calls, published, mount_calls = [], [], [], []
    state = SimpleNamespace(error=None)

    def run_turn(**kwargs):
        model_calls.append(kwargs)
        if state.error is not None:
            raise state.error
        return SimpleNamespace(response="done", session_id="test-session", turn_id="test-turn", usage={})

    client = SimpleNamespace(home=tmp_path, run_turn=run_turn)
    backend = kimi_backend.KimiBackend(client=client)
    # Remove live gateway/account/profile/usage I/O, keeping execute and offer real.
    monkeypatch.setattr(backend, "turn_scope", lambda *_: nullcontext())
    monkeypatch.setattr(backend, "client_turn_options", lambda *_: {})
    monkeypatch.setattr(backend, "record_provider_compaction", lambda **_: None)
    monkeypatch.setattr(backend, "observe_turn_usage", lambda **_: None)
    monkeypatch.setattr(native_options, "prepare_invocation", lambda invocation: invocation)
    monkeypatch.setattr(kimi_backend.kimi_portal_tools, "service_ready", lambda _: True)
    monkeypatch.setattr(kimi_backend, "publish_catalog", lambda catalog, home: published.append(catalog))

    hatg = {"resource_id": HATG_REF, "title": "Portal ISA", "description": "Portal instructions",
            "usage": "Call an instruction", "name": "hatg_instruction", "mount": {"type": "builtin", "name": "hatg_instruction"}}
    lookup = {"resource_id": REF, "title": "Pulse", "name": "pulse", "description": "Pulse", "usage": "Read",
              "mount": {"type": "builtin", "name": "pulse"}}
    records = {HATG_REF: hatg, REF: lookup}
    monkeypatch.setattr(tool_store, "builtin_tool_id", lambda key: HATG_REF)
    monkeypatch.setattr(tool_store, "get_tools", lambda refs: {ref: records[ref] for ref in refs})
    def catalog(*, scope):
        assert scope == "tool"
        mount_calls.append(scope)
        return {"GetPulse": SimpleNamespace(tool="pulse", surface="tool", owner="web", mutates=False, description="Pulse",
                schema=lambda: {"input_schema": {"type": "object"}})}
    monkeypatch.setattr(resident_tools, "instruction_catalog", catalog)
    context = backend_contracts.BackendContext(
        emit_event=lambda name, payload: events.append((name, payload)),
        cancellation_requested=lambda: False,
        set_interrupt_target=lambda *_: None,
    )
    service = backend_services.AgentSessionService(providers={"kimi": backend}, harness=NoHarnessLoop())
    return SimpleNamespace(backend=backend, context=context, service=service, events=events,
                           model_calls=model_calls, published=published, mount_calls=mount_calls, state=state)


def invocation(*, kind="builtin", required=False, operation="turn"):
    config = {"schema": "tfi.resident-capabilities.v1", "tools": [
        {"ref": HATG_REF, "enabled": True, "required": required and kind == "builtin"}],
        "skills": []}
    if kind == "pulse":
        config["tools"].append({"ref": REF, "enabled": True, "required": required, "capabilities": ["GetPulse"]})
    request = ExecutionRequest(
        execution_id="execution-delivery-test", actor="resident_test", prompt="do work",
        service_type="agent_session", provider="kimi", operation=operation,
        cwd="/tmp", permission_profile="default",
        runtime_options={"runtime_settings": {"capability_config": config}},
        metadata={"resident_id": "resident_test"},
    )
    return backend_contracts.BackendInvocation(request=request,
        session=RuntimeSession("resume", "resident:test", "test-session", False),
        user_prompt="do work", system_context="", attach_system_context=False,
        is_new_backend_session=False, harness_tools=(BUILTIN,), harness_capabilities=frozenset({"portal_tools"}))


def fail_offer(monkeypatch, reason):
    def failure(*args, **kwargs):
        raise RuntimeError("isolated catalog failure")
    if reason == "service_not_ready":
        monkeypatch.setattr(kimi_backend.kimi_portal_tools, "service_ready", lambda _: False)
    elif reason == "publish_failure":
        monkeypatch.setattr(kimi_backend, "publish_catalog", failure)
    elif reason == "prepare_failure":
        monkeypatch.setattr(native_harness_tools, "prepare_tools", failure)
    elif reason == "empty_catalog":
        monkeypatch.setattr(native_harness_tools, "prepare_tools", lambda *_: ([], None))
    else:
        raise AssertionError(reason)


def deliveries(runtime):
    return [data for name, data in runtime.events if name == "resident_capability_delivery"]


@pytest.mark.parametrize("reason", ["service_not_ready", "publish_failure", "prepare_failure", "empty_catalog"])
def test_optional_empty_kimi_catalog_never_reports_sent(runtime, monkeypatch, reason):
    fail_offer(monkeypatch, reason)
    result = runtime.service.execute(invocation(), runtime.context)
    assert result.output["message"] == "done"
    assert len(runtime.model_calls) == 1 and runtime.model_calls[0]["tools"] == []
    assert result.available_harness_tool_names == frozenset()
    observed = deliveries(runtime)
    assert len(observed) == 1
    assert observed[0]["delivery"] == "unknown" and observed[0]["acceptance"] == "unknown"


@pytest.mark.parametrize("kind", ["builtin", "pulse"])
@pytest.mark.parametrize("reason", ["service_not_ready", "publish_failure", "prepare_failure", "empty_catalog"])
def test_required_kimi_tools_missing_from_offer_allow_model_turn(runtime, monkeypatch, kind, reason):
    fail_offer(monkeypatch, reason)
    result = runtime.service.execute(invocation(kind=kind, required=True), runtime.context)
    assert result.output["message"] == "done"
    assert len(runtime.model_calls) == 1 and runtime.model_calls[0]["tools"] == []
    assert all(data["delivery"] != "sent" for data in deliveries(runtime))
    if kind == "pulse":
        assert runtime.mount_calls == ["tool"]


def test_successful_delivery_uses_only_names_returned_by_real_kimi_adapter(runtime, monkeypatch):
    prepare = native_harness_tools.prepare_tools

    def subset(invocation, context):
        catalog, dispatch = prepare(invocation, context)
        return [entry for entry in catalog if entry["name"] == "hatg_instruction"], dispatch

    monkeypatch.setattr(native_harness_tools, "prepare_tools", subset)
    result = runtime.service.execute(invocation(kind="pulse"), runtime.context)
    assert runtime.mount_calls == ["tool"]
    assert result.available_harness_tool_names == frozenset({"hatg_instruction"})
    assert [entry["name"] for entry in runtime.model_calls[0]["tools"]] == ["hatg_instruction"]
    observed = {data["alias"]: data for data in deliveries(runtime)}
    assert observed["hatg_instruction"]["delivery"] == "sent"
    assert observed["pulse__GetPulse"]["delivery"] == "unknown"
    assert all(data["acceptance"] == "unknown" for data in observed.values())


def test_completed_adapter_without_delivery_receipt_remains_unknown(runtime):
    prepared = assembly.prepare(invocation(), runtime.context)
    assembly.observe_delivery(prepared, runtime.context, completed=True)
    assert deliveries(runtime)[-1]["delivery"] == "unknown"


@pytest.mark.parametrize("error", [ValueError("isolated turn error"), InterruptedError("isolated cancellation")])
def test_error_or_cancelled_turn_never_reports_sent(runtime, error):
    runtime.state.error = error
    with pytest.raises(type(error), match="isolated"):
        runtime.service.execute(invocation(), runtime.context)
    observed = deliveries(runtime)
    assert len(observed) == 1
    assert observed[0]["delivery"] == "unknown" and observed[0]["acceptance"] == "unknown"


def test_turn_left_to_the_next_worker_reports_no_delivery(runtime):
    """交给下一个 Worker 的轮次不报告交付证据

    Worker 交接时轮次仍在运行，接手的 Worker 在轮次结束后报告交付；删除 Worker 不写失败证据。
    """
    runtime.state.error = NativeAgentDetached("left")
    with pytest.raises(ExecutionRecoveryDeferred):
        runtime.service.execute(invocation(), runtime.context)
    assert deliveries(runtime) == []


@pytest.mark.parametrize("operation", ["create", "fork"])
def test_create_or_fork_never_claims_tool_delivery_from_names_alone(runtime, operation):
    prepared = assembly.prepare(invocation(operation=operation), runtime.context)
    assembly.observe_delivery(prepared, runtime.context, completed=True,
                              available_names=frozenset({"hatg_instruction"}))
    assert deliveries(runtime)[-1]["delivery"] == "unknown"


def test_required_module_without_selected_operations_does_not_block_optional_kimi_turn(runtime, monkeypatch):
    before = invocation()
    config = before.request.runtime_options["runtime_settings"]["capability_config"]
    config["tools"].append({"ref": REF, "enabled": True, "required": True, "capabilities": []})
    fail_offer(monkeypatch, "service_not_ready")
    result = runtime.service.execute(before, runtime.context)
    assert result.output["message"] == "done"
    assert runtime.model_calls[0]["tools"] == []
    assert runtime.mount_calls == []
    assert deliveries(runtime)[-1]["delivery"] == "unknown"
