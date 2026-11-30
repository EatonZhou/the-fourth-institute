"""
:module: operations.runtime
"""
import hashlib
import json
from types import SimpleNamespace

import pytest

from management_portal.execution.providers.codex import execution_context as locator
from management_portal.execution.harness.artifacts import HarnessArtifactStore
from management_portal.execution.worker_manager import ExecutionWorkerManager
from management_portal.society_service.graph.artifacts import ArtifactStore
from management_portal.society_service.resident.prepared_input_admission import fresh_text_constraints
from tests.support.input_variants_test_support import context, invocation, select_input_variant


def test_locator_preserves_route_and_thread(tmp_path, monkeypatch):
    monkeypatch.setattr(locator, "_root", lambda: tmp_path)
    path = tmp_path / "receipt"
    name = "a" * 64 + ".json"
    path.write_text(json.dumps(dict(schema="future", route="r", thread="t", filename=name)))
    assert locator._read(path, "r", "t") == tmp_path / name
    with pytest.raises(ValueError):
        locator._read(path, "r", "other")


def test_lease_requires_process_and_fresh_expiry(tmp_path):
    path = tmp_path / "health"
    worker = SimpleNamespace(health_path=path, worker_id="w", build_id="b", process=SimpleNamespace(pid=42))
    path.write_text(json.dumps(dict(schema="future", worker_id="w", build_id="b", pid=42,
                                    owner_bound_executions=[dict(execution_id="e", lease_expires_at=10)])))
    manager = object.__new__(ExecutionWorkerManager)
    assert manager._owner_bound(worker, 9)
    assert not manager._owner_bound(worker, 10)
    worker.process.pid += 1
    assert not manager._owner_bound(worker, 9)


def test_artifact_identity_and_integrity(tmp_path):
    validate = HarnessArtifactStore._validate_envelope
    envelope = dict(schema="future", content="", sha256=hashlib.sha256(b"").hexdigest(), handle="h")
    validate(envelope, expected_handle="h")
    with pytest.raises(RuntimeError):
        validate(envelope, expected_handle="other")
    del envelope["content"]
    with pytest.raises(RuntimeError):
        validate(envelope, expected_handle="h")
    store = ArtifactStore(tmp_path / "effect")
    ref = store.put("lineage", "activation", {"ok": True}, purpose="output")
    ref["schema"] = "future"
    assert store.read("lineage", "activation", ref) == {"ok": True}
    with pytest.raises(ValueError):
        store.read("lineage", "other", ref)


def test_frozen_variant_version_preserves_binding():
    call = invocation()
    call.request.metadata["input_variants"]["version"] = 999
    saved = []
    first = select_input_variant(call, context(saved.append))
    frozen = {**saved[0], "version": 999}
    resumed = invocation(call.request, {"input_variant": frozen})
    assert select_input_variant(resumed, context(saved.append)).user_prompt == first.user_prompt
    frozen["execution_id"] = "other"
    with pytest.raises(ValueError):
        select_input_variant(resumed, context(saved.append))


@pytest.mark.parametrize("label", [{}, {"version": True}, {"version": "future"}])
def test_text_constraints_keep_fresh_only_and_boolean(label):
    from management_portal.execution.native.options import KimiOptions, kimi_text_only
    from management_portal.society_service.lineage.program_runtime import _delivery_profile
    from management_portal.society_service.resident.execution_domain import validate_text_only_input

    value = {**label, "text_only": True, "context": "fresh"}
    options = {"execution_constraints": value}
    assert fresh_text_constraints(value)
    assert _delivery_profile({"isolated": True, **options})["execution_constraints"] == value
    assert validate_text_only_input({"raw_message": "work", **options}) == value
    call = invocation()
    call.request.runtime_options.update(options, tools=["Read", "Task"], allow_subagents=True)
    restricted = KimiOptions().prepare(call).request.runtime_options
    assert restricted["tools"] == [] and restricted["permission_mode"] == "manual"
    with pytest.raises(ValueError):
        _delivery_profile({"isolated": False, **options})
    with pytest.raises(ValueError):
        validate_text_only_input({"raw_message": "work", "input_media": ["image"], **options})
    for change in (dict(text_only=1), dict(context="session"), dict(extra=True)):
        invalid = {**value, **change}
        assert not fresh_text_constraints(invalid)
        with pytest.raises(ValueError):
            kimi_text_only({"execution_constraints": invalid})


def test_workflow_reuses_bound_fresh_text_effect_across_labels(monkeypatch):
    from management_portal.society_service.workflow import lineage_workflows as workflows

    constraints = {"context": "fresh", "text_only": True}
    steps = dict(event="event", effect="effect", target="target", invoke="invoke")
    state = dict(steps=steps, resident_id="r", lineage_id="l", prompt_sha256=hashlib.sha256(b"work").hexdigest())
    graph = {"nodes": [{"id": "r"}], "program": {
        "components": [{"id": "event"}, {"id": "effect", "config": workflows._deliver_effect_config(
            "work", execution_constraints={**constraints, "version": "old"})}],
        "wires": [dict(id="target", kind="target", source="effect", target="r"),
                  dict(id="invoke", kind="route", source="event", target="effect", config={"context_policy": "fresh"})]}}
    monkeypatch.setattr(workflows, "get_workflow_binding_store", lambda: SimpleNamespace(get=lambda *args: state))
    monkeypatch.setattr(workflows, "lineage_graph", lambda *args: graph)
    install = workflows.WorkflowBindings().install
    args = dict(actor="user", lineage_id="l", resident_id="r", name="job", title="job", prompt="work")
    assert install(**args, context_policy="fresh", execution_constraints=constraints)["effect_id"] == "effect"
    for policy, invalid in [("session", constraints), ("fresh", {**constraints, "text_only": 1}),
                            ("fresh", {**constraints, "tools": []})]:
        with pytest.raises(ValueError, match="Constrained workflow"):
            install(**args, context_policy=policy, execution_constraints=invalid)
