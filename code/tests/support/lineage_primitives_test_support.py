"""Shared fixtures and builders for lineage generic primitives."""

from __future__ import annotations

from tests.support import society_service_test_support as lineage_test_support
from tests.support.society_service_test_support import install_resource_boundary
from copy import deepcopy
from pathlib import Path
import pytest
from management_common.operation.errors import OperationError
from management_portal.society_service.lineage import domain as lineage_domain
from management_portal.society_service.lineage import program_runtime as lineage_program_runtime
from management_portal.society_service.lineage import aggregate as lineage_aggregate
from tests.support.effect_script_support import effect_config
from tests.support.execution_layer_test_support import bind_test_execution_owner
from tests.support.instance_test_support import lineage_folders


ACTOR = "sample_admin"


DELIVER = effect_config("DeliverMessage", {"resident_id": {"from": "endpoint.target"}}, ["target"])


WORK_A = "resident_aaaaaaaaaaaa"


WORK_B = "resident_bbbbbbbbbbbb"


WORK_C = "resident_cccccccccccc"


def _worker(resident_id: str, title: str = "") -> dict:
    return {
        "id": resident_id,
        "title": title or resident_id,
        "status": "idle",
    }


@pytest.fixture()
def primitive_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch, request,
) -> Path:
    root = tmp_path / "lineages"
    monkeypatch.setattr(lineage_aggregate, "DATA_ROOT", root)
    lineage_folders(monkeypatch, root / "lineages")
    install_resource_boundary(monkeypatch)
    bind_test_execution_owner(tmp_path, monkeypatch, request)
    monkeypatch.setattr(
        lineage_test_support,
        "NODE_ACTIVE_JOB_RESOLVER",
        lambda _node, _actor: False,
    )
    monkeypatch.setattr(
        lineage_test_support,
        "LATEST_COMPLETED_MESSAGE_RESOLVER",
        lambda _resident_id, _actor: {},
    )
    monkeypatch.setattr(lineage_test_support, "RESIDENT_INPUT_STATE_RESOLVER", None)
    return root


def exercise_effect_failure_event_source(
    primitive_store: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Effect 不可重试的失败经 watch 它的 effect.failed 事件源通知，触发路径记录调用错误"""
    lineage_test_support.install_registered_lineage_members(monkeypatch)
    sent: list[str] = []

    def send(node: dict, _prompt: str, _actor: str) -> dict:
        resident_id = str(node["id"])
        if resident_id == WORK_A:
            # This case exercises an owner-confirmed terminal rejection. An
            # unqualified transport exception leaves commit state unknown.
            raise OperationError("target transport unavailable", code="instruction.failed",
                                 retryable=False, commit_state="not_committed")
        sent.append(resident_id)
        return {"message_id": "job_failure_observer"}

    monkeypatch.setattr(lineage_test_support, "NODE_MESSAGE_SENDER", send)
    created = lineage_test_support.create_lineage_with_resident_members(
        {
            "title": "Explicit Effect failure observer",
            "nodes": [_worker(WORK_A), _worker(WORK_B)],
            "program": {
                "components": [
                    {
                        "id": "event_source_failure_start",
                        "kind": "event_source",
                        "config": {
                            "event_type": "manual.triggered",
                        },
                    },
                    {
                        "id": "effect_failure_subject",
                        "kind": "effect",
                        "config": deepcopy(DELIVER),
                    },
                    {
                        "id": "event_source_effect_failure",
                        "kind": "event_source",
                        "config": {
                            "event_type": "effect.failed",
                        },
                    },
                ],
                "wires": [
                    {
                        "id": "wire_watch_effect_failure",
                        "kind": "watch",
                        "source": "event_source_effect_failure",
                        "source_port": "watch",
                        "target": "effect_failure_subject",
                    },
                    {'id': 'wire_failure_start', 'kind': 'route', 'source': 'event_source_failure_start', 'target': 'effect_failure_subject'},
                    {
                        "id": "wire_failure_target",
                        "kind": "target",
                        "source": "effect_failure_subject",
                        "target": WORK_A,
                    },
                    {'id': 'wire_failure_observer', 'kind': 'route', 'source': 'event_source_effect_failure', 'target': WORK_B, 'config': {'invoke_profiles': {'agent': {'arguments': {'prompt': {'value': 'Handle the failed Effect.'}}}}, 'include_envelope': False}},
                ],
            },
        },
        ACTOR,
    )

    emitted = lineage_domain.emit_program_manual_event(
        created["lineage_id"],
        {"event_source_id": "event_source_failure_start"},
        ACTOR,
    )

    failed = emitted["results"][0]
    assert failed["status"] == "failed"
    assert failed["typed_outputs"]["retryable"] is False, failed["error"]
    assert "target transport unavailable" in failed["error"]
    assert failed["failure_event"]["type"] == "effect.failed"
    assert failed["watcher_dispatches"][0]["matched_count"] == 1
    assert sent == [WORK_B]
    from management_portal.society_service.graph import paths as trigger_paths
    path = trigger_paths.get(created["lineage_id"], emitted["trigger_path_id"])
    [effect] = [step for step in path["steps"] if step["kind"] == "effect"]
    finished = trigger_paths.effect_finished(created["lineage_id"], effect["activation_key"])
    assert finished["status"] == "failed"
    assert finished["outputs"] == failed["typed_outputs"]
    [call] = finished["calls"]
    assert call["instruction"] == "DeliverMessage" and call["instruction_id"]
    assert call["error"]["commit_state"] == "not_committed"
    assert call["error"]["retryable"] is False
    runtime = lineage_program_runtime.read_runtime(
        created["lineage_id"]
    )
    assert "wire_failure_start" not in runtime["event_wires"]
