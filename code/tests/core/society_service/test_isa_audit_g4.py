"""Behavior regressions for the G4 ISA audit; no live services are mutated.

:module: spec.design-governance
"""
from tests.support.isa_audit_g4_test_support import event_wire, make_lineage, source
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from management_portal.hatg.contracts import InstructionCall, InstructionContext
from management_portal.society_service.graph import runtime as component_runtime, path_observation as trigger_path_observation, paths as trigger_paths; from management_portal.society_service.lineage import domain as lineage_domain, graph_edits as lineage_graph_edits, primitives as lineage_primitives, program_arguments as lineage_program_arguments, program_diagnostics as lineage_program_diagnostics, program_occurrences as lineage_program_occurrences, program_runtime as lineage_program_runtime, program_wire_queue as lineage_program_wire_queue, reads as lineage_reads, resident_controls as lineage_resident_controls, state as lineage_state
from management_portal.society_service.isa import build_kernel, definition, runs
from management_portal.society_service.lineage.program_packet_routing import input_prompt
from tests.support.lineage_primitives_test_support import primitive_store, ACTOR, WORK_A
from tests.support.lineage_program_runtime_claims_test_support import lineage_id
from tests.support.effect_script_support import effect_config, lower_effect_call










def test_isa_clone_commits_and_resolves_local_ref(primitive_store):
    """ApplyLineageChanges 的 clone 操作提交新组件，后续操作可用 $ref 引用它"""
    current = make_lineage([source()])
    result = build_kernel().execute(InstructionCall.from_payload({
        "instruction": "ApplyLineageChanges", "arguments": {
            "lineage_id": current["lineage_id"], "operations": [
                {"op": "clone", "kind": "component", "id": "event_source_start", "ref": "copy",
                 "value": {"title": "Copied"}},
                {"op": "update", "kind": "component", "id": "$ref:copy", "changes": {"title": "Renamed"}},
            ],
        },
    }), InstructionContext(caller=ACTOR, entry="web"))
    assert result.status == "committed", result.error
    cloned_id = result.result["refs"]["copy"]
    assert cloned_id in result.result["created_ids"]
    saved = lineage_reads.get_lineage(current["lineage_id"], ACTOR)
    assert next(c for c in saved["program"]["components"] if c["id"] == cloned_id)["title"] == "Renamed"


def test_effect_resolves_nested_upstream_output():
    """Effect 参数可以引用上游事件中嵌套的输出字段"""
    event = lineage_primitives.make_event("effect.succeeded", payload={"outputs": {"component_id": "effect_aaaaaaaaaaaa"}})
    call = lower_effect_call("lineage_aaaaaaaaaaaa", "effect_b", {**effect_config("ApplyLineageChanges", {
            "operations": {"value": [{"op": "delete", "kind": "component", "id": "$event.outputs.component_id"}]},
        }), "endpoints": {}}, lineage_primitives.EffectInvocation(id="invoke_b", activation=event))
    assert call["arguments"]["operations"][0]["id"] == "effect_aaaaaaaaaaaa"


def test_resident_deletion_reports_removed_wire(primitive_store, monkeypatch):
    """删除 Resident 时结果列出随之删除的连线"""
    # Filesystem archiving belongs to Resident deletion; exercise the graph edit and its public result here.
    monkeypatch.setattr(lineage_domain.resident_domain, "delete_resident_identities", lambda *_, removed_family_ids=(): None)
    current = make_lineage([source()], [event_wire()])
    result = lineage_graph_edits.apply_lineage_changes(current["lineage_id"], {"resident_ids": [WORK_A]}, ACTOR)
    assert {WORK_A, "wire_start"} <= set(result["deleted_ids"])


@pytest.mark.parametrize("mapping,expected", [
    ({"prompt": {"value": "Fixed"}}, "Fixed\n\nInput"),
    ({"prompt": {"from": "event.payload.prompt"}}, "Input"),
    ({"prompt": {"concat": [{"value": "Fixed: "}, {"from": "event.payload.prompt"}]}}, "Fixed: Input"),
])
def test_direct_event_combines_input_once(mapping, expected):
    """事件直连 Resident 时固定提示与事件输入只拼接一次"""
    event = lineage_primitives.make_event("manual.triggered", payload={"prompt": "Input"})
    packet = lineage_primitives.event_packet(event).to_dict()
    actual = input_prompt(packet, lineage_program_arguments.resolve_invocation_argument_mapping(mapping, event, packet=packet), mapping)
    assert actual == expected


def test_direct_event_delivers_content_parts(primitive_store, monkeypatch):
    """手动事件携带的 content_parts 随消息投递给 Resident"""
    received = []
    def send(node, prompt, actor, **kwargs):
        received.append({"text": prompt, "parts": kwargs.get("input_media")})
        return {"message_id": "message_g4"}
    monkeypatch.setattr(lineage_resident_controls, "_send_node_message", send)
    monkeypatch.setattr(lineage_domain, "_send_node_message", send)
    current = make_lineage([source()], [event_wire()])
    parts = [{"type": "file", "path": "/tmp/input.txt"}]
    lineage_domain.emit_program_manual_event(current["lineage_id"], {
        "event_source_id": "event_source_start", "prompt": "Input", "content_parts": parts,
    }, ACTOR)
    assert received and received[0]["parts"] == parts
    assert "Input" in received[0]["text"]


@pytest.mark.parametrize("mode", ["forget", "fence"])
def test_definition_change_keeps_paused_state(lineage_id, mode):
    """事件源定义变更后保留暂停状态和暂停时间"""
    with lineage_program_runtime._runtime_transaction(lineage_id) as runtime:
        runtime["event_sources"]["event_source_start"] = {"paused": True, "paused_at": "2026-01-01T00:00:00Z"}
    if mode == "fence":
        lineage_program_occurrences.fence_event_source_contract_preserving_fire_budget(lineage_id, "event_source_start")
    else:
        lineage_program_occurrences.forget_event_source(lineage_id, "event_source_start", preserve_pause=True)
    saved = lineage_program_runtime.read_runtime(lineage_id)["event_sources"]["event_source_start"]
    assert saved["paused"] is True
    assert saved["paused_at"] == "2026-01-01T00:00:00Z"


def test_expired_delivery_remains_observable_after_notification(lineage_id, monkeypatch):
    """过期投递只通知一次，之后触发路径仍可观测为失败"""
    class Clock(datetime):
        current = datetime(2026, 1, 1, tzinfo=timezone.utc)
        @classmethod
        def now(cls, tz=None):
            return cls.current
    monkeypatch.setattr(lineage_program_runtime, "datetime", Clock)
    event = lineage_primitives.make_event("manual.triggered").to_dict()
    identity = trigger_paths.begin_event(lineage_id, "event_source_start", event, cause_kind="input", cause_id="test")
    event["payload"]["trigger_path_id"] = identity
    lineage_program_wire_queue.defer_event_for_wire(lineage_id, "event_source_start", "wire_start", "cursor_start",
        event, policy="queue", expires_after_seconds=1)
    trigger_paths.event_settled(identity, "event_source_start", event["id"])
    Clock.current += timedelta(seconds=2)
    first = lineage_program_wire_queue.claim_expired_deliveries(lineage_id)
    assert len(first) == 1
    assert lineage_program_wire_queue.claim_expired_deliveries(lineage_id) == []
    Clock.current += timedelta(seconds=121)
    retry = lineage_program_wire_queue.claim_expired_deliveries(lineage_id)
    assert len(retry) == 1 and retry[0]["dispatch_token"] != first[0]["dispatch_token"]
    lineage_program_wire_queue.finish_expired_deliveries(lineage_id, first, 1)
    assert lineage_program_runtime.read_runtime(lineage_id)["expired_deliveries"] == retry
    lineage_program_wire_queue.finish_expired_deliveries(lineage_id, retry, 1)
    assert lineage_program_runtime.read_runtime(lineage_id)["expired_deliveries"] == []
    observed = trigger_path_observation.observe(lineage_id, {"trigger_path_id": identity})
    assert observed["path"]["status"] == "failed"


def budget_lineage():
    return make_lineage([source({"event_type": "manual.triggered", "max_fires": 1}),
        source({"event_type": "budget.exhausted"}, "event_source_budget")], [{
            "id": "wire_watch", "kind": "watch", "source": "event_source_budget", "source_port": "watch",
            "target": "event_source_start",
        }])


def test_budget_exhaustion_notifies_once_per_generation(primitive_store):
    """事件源触发次数用尽时每一代只发一次 budget.exhausted 事件"""
    current = budget_lineage()
    lineage_id = current["lineage_id"]
    first = lineage_domain.emit_program_manual_event(lineage_id, {"event_source_id": "event_source_start"}, ACTOR)
    second = lineage_domain.emit_program_manual_event(lineage_id, {"event_source_id": "event_source_start"}, ACTOR)
    assert first["budget_exhausted_events"]
    assert not second.get("budget_exhausted_events")
    assert lineage_program_runtime.read_runtime(lineage_id)["event_sources"]["event_source_budget"]["fire_count"] == 1


def test_runtime_derived_event_starts_an_independent_path(primitive_store):
    """运行时派生的事件开启独立的触发路径"""
    current = budget_lineage()
    emitted = lineage_domain.emit_program_manual_event(current["lineage_id"], {"event_source_id": "event_source_start"}, ACTOR)
    derived = emitted["budget_exhausted_events"][0]
    assert derived["trigger_path_id"] != emitted["trigger_path_id"]
    assert trigger_path_observation.observe(current["lineage_id"], {"trigger_path_id": derived["trigger_path_id"]})["path"]["occurrence_id"]


def activity(queue=0, active=False):
    return {"captured_at": "2026-10-01T00:01:00Z", "resident_ids": [WORK_A],
        "active_resident_ids": [WORK_A] if active else [], "residents": {WORK_A: {
            "resident_id": WORK_A, "active": active, "status": "running" if active else "idle",
            "message_id": "message_active" if active else "", "started_at": "2026-10-01T00:00:00Z",
            "queue_count": queue, "oldest_queued_at": "",
        }}}


def test_queue_pressure_baselines_before_crossing(primitive_store):
    """队列压力事件先建立基线，只在队列长度从低于阈值越过阈值时触发"""
    current = make_lineage([source({"event_type": "resident.queue_pressure_exceeded", "queue_length_threshold": 3})], [{
        "id": "wire_watch", "kind": "watch", "source": "event_source_start", "source_port": "watch",
        "target": WORK_A,
    }])
    reconcile = lambda queue: lineage_domain.reconcile_lineage_system_events(current["lineage_id"], ACTOR,
        resident_activity_snapshot=activity(queue=queue))
    assert reconcile(5)["events"] == []
    assert reconcile(0)["events"] == []
    crossed = reconcile(5)
    assert len(crossed["events"]) == 1
    assert crossed["events"][0]["event"]["type"] == "resident.queue_pressure_exceeded"
    assert reconcile(5)["events"] == []


def test_default_event_source_uses_work_finished():
    """新建事件源默认监听 resident.work_finished"""
    from management_portal.society_service.lineage import program_components as lineage_program_components
    assert lineage_program_components._event_source_config({})["event_type"] == "resident.work_finished"


@pytest.mark.parametrize("from_source", ["event.payload.prompt", "packet.message.text"])
def test_effect_without_envelope_cannot_read_envelope(from_source):
    """不含信封的 Effect 读不到事件载荷和消息内容，只能用映射参数和默认值"""
    event = lineage_primitives.make_event("manual.triggered", payload={"prompt": "Private envelope"})
    invocation = lineage_primitives.EffectInvocation(id="invoke_test", activation=event,
        arguments={"note": "Mapped"}, packet={"message": {"text": "Private message"}}, include_envelope=False)
    definition = {**effect_config("CreateNotification", {
        "title": {"from": from_source, "default": "No envelope"}, "message": {"from": "invocation.note"},
    }), "endpoints": {}}
    assert lower_effect_call("lineage_aaaaaaaaaaaa", "effect_a", definition, invocation)["arguments"] == {
        "title": "No envelope", "message": "Mapped",
    }


@pytest.mark.parametrize("event_type", ["resident.work_started", "resident.work_duration_exceeded"])
def test_resume_observer_baselines_paused_work(primitive_store, event_type):
    """恢复监听事件源时以正在进行的工作为基线，不补发开始或超时事件"""
    config = {"event_type": event_type}
    if event_type == "resident.work_duration_exceeded":
        config["duration_seconds"] = 1
    current = make_lineage([source(config)], [{
        "id": "wire_watch", "kind": "watch", "source": "event_source_start", "source_port": "watch",
        "target": WORK_A,
    }])
    lineage_id = current["lineage_id"]
    component_runtime.set_paused(lineage_id, "event_source_start", True, ACTOR)
    component_runtime.set_paused(lineage_id, "event_source_start", False, ACTOR)
    result = lineage_domain.reconcile_lineage_system_events(lineage_id, ACTOR, resident_activity_snapshot=activity(active=True))
    assert result["events"] == []


def test_countdown_emits_time_reached(primitive_store, monkeypatch):
    """倒计时事件源到时发出 time.reached 事件"""
    class Clock(datetime):
        current = datetime(2026, 1, 1, tzinfo=timezone.utc)
        @classmethod
        def now(cls, tz=None):
            return cls.current
    monkeypatch.setattr(lineage_program_runtime, "datetime", Clock)
    monkeypatch.setattr(lineage_state, "datetime", Clock)
    current = make_lineage([source({"event_type": "time.reached", "schedule_mode": "countdown", "delay_seconds": 1})])
    lineage_domain.reconcile_lineage_system_events(current["lineage_id"], ACTOR)
    Clock.current += timedelta(seconds=120)
    monkeypatch.setattr(lineage_state, "_scheduled_time_reached", lambda _: True)
    monkeypatch.setattr(lineage_domain, "_scheduled_time_reached", lambda _: True)
    result = lineage_domain.reconcile_lineage_system_events(current["lineage_id"], ACTOR)
    assert result["events"][0]["event"]["type"] == "time.reached"


def test_deleted_operator_executor_leaves_diagnosable_operator(primitive_store, monkeypatch):
    """删除 Resident 后保留 Effect，报告失去目标的端口。"""
    monkeypatch.setattr(lineage_domain.resident_domain, "delete_resident_identities", lambda *_, removed_family_ids=(): None)
    effect_id = "effect_send"
    current = make_lineage([{"id": effect_id, "kind": "effect", "config": effect_config(
        "DeliverMessage", {"resident_id": {"from": "endpoint.target"}}, ["target"])}],
        [{"id": "wire_target", "kind": "target", "source": effect_id, "source_port": "target", "target": WORK_A}])
    result = lineage_graph_edits.apply_lineage_changes(current["lineage_id"], {"resident_ids": [WORK_A]}, ACTOR)
    program = result["lineage"]["program"]
    assert "wire_target" in result["deleted_ids"]
    diagnostics = lineage_program_diagnostics.program_diagnostics(program, result["lineage"]["nodes"])
    assert any(d["code"] == "effect.missing_target" and d["item_id"] == effect_id for d in diagnostics)


def test_resume_duration_observer_rearms_after_idle_sample(primitive_store):
    """恢复后的工作超时监听在观察到空闲后重新生效，下一次工作超时时触发"""
    current = make_lineage([source({"event_type": "resident.work_duration_exceeded", "duration_seconds": 1})], [{
        "id": "wire_watch", "kind": "watch", "source": "event_source_start", "source_port": "watch",
        "target": WORK_A,
    }])
    lineage_id = current["lineage_id"]
    component_runtime.set_paused(lineage_id, "event_source_start", True, ACTOR)
    component_runtime.set_paused(lineage_id, "event_source_start", False, ACTOR)
    idle = lineage_domain.reconcile_lineage_system_events(lineage_id, ACTOR, resident_activity_snapshot=activity())
    assert idle["events"] == []
    next_job = lineage_domain.reconcile_lineage_system_events(lineage_id, ACTOR, resident_activity_snapshot=activity(active=True))
    assert len(next_job["events"]) == 1


@pytest.mark.parametrize("denied", [False, True])
def test_expiry_replays_only_unfinished_notices_after_interruption(lineage_id, monkeypatch, denied):
    """过期通知中途断开时，保留未发出的通知和原身份，重试只处理余项。"""
    from contextlib import nullcontext
    from management_common.principal.principal_core import OperationIdentity
    from management_portal.society_service.lineage import program_backlog, program_event_dispatch

    class Clock(datetime):
        current = datetime.now(timezone.utc)
        @classmethod
        def now(cls, tz=None):
            return cls.current

    monkeypatch.setattr(lineage_program_runtime, "datetime", Clock)
    from tests.support.society_service_test_support import _install_isolated_portal_access
    _install_isolated_portal_access(monkeypatch)
    notices = []
    for i in range(3):
        event = lineage_primitives.make_event("manual.triggered", correlation=f"expiry-{i}",
            identity=OperationIdentity.for_actor(ACTOR).to_dict()).to_dict()
        identity = trigger_paths.begin_event(lineage_id, "event_source_start", event, cause_kind="input", cause_id=str(i))
        event["payload"]["trigger_path_id"] = identity
        lineage_program_wire_queue.defer_event_for_wire(
            lineage_id, "event_source_start", "wire_start", f"cursor_{i}", event, policy="queue", expires_after_seconds=1)
        trigger_paths.event_settled(identity, "event_source_start", event["id"])
        notices.append(event["id"])
    Clock.current += timedelta(seconds=2)
    sent = []
    authority = SimpleNamespace(lineage_scope=lambda lid: nullcontext(), read_lineage=lambda *a, **kw: {},
                                ensure_manager=lambda *a: None, event_authority=lambda: None)
    monkeypatch.setattr(program_backlog, "_compiled_program", lambda _: {})

    def watch(lid, plan, actor, *, original_event, cursor_suffix, **kwargs):
        assert actor == ACTOR
        sent.append((original_event.id, cursor_suffix))
        if len(sent) == 2:
            raise ConnectionError("interrupted after one completion")
        return [{"ok": True}]

    monkeypatch.setattr(program_event_dispatch, "_dispatch_program_runtime_event_watchers", watch)
    def dispatch():
        return program_backlog.dispatch_expired_deliveries(lineage_id, ACTOR, authority=authority)

    if denied:
        def deny(*args):
            raise PermissionError("former manager")
        monkeypatch.setattr(authority, "ensure_manager", deny)
        failures = dispatch()
        assert [item["status"] for item in failures] == ["failed"] * 3
        for item in failures:
            path = trigger_path_observation.observe(lineage_id, {"trigger_path_id": item["trigger_path_id"]})
            assert path["path"]["status"] == "failed"
        assert not sent and not dispatch()
        return
    with pytest.raises(ConnectionError, match="interrupted"):
        dispatch()
    saved = lineage_program_runtime.read_runtime(lineage_id)["expired_deliveries"]
    assert [row["event"]["id"] for row in saved] == notices[1:]
    assert len(dispatch()) == 2
    assert sent[1] == sent[2]
    assert [item[0] for item in sent] == [notices[0], notices[1], *notices[1:]]
    assert not dispatch()


def test_expiry_watchers_distinguish_fanout_and_reuse_receipt_after_commit(lineage_id, monkeypatch):
    """One Event and cursor can expire on two wires. A retry owns the same watcher occurrence."""
    from contextlib import nullcontext
    from management_common.principal.principal_core import OperationIdentity
    from management_portal.society_service.lineage import program_backlog
    from tests.support.society_service_test_support import _install_isolated_portal_access

    _install_isolated_portal_access(monkeypatch)
    source = "event_source_start"
    event = lineage_primitives.make_event("manual.triggered", identity=OperationIdentity.for_actor(ACTOR).to_dict()).to_dict()
    path = trigger_paths.begin_event(lineage_id, source, event, cause_kind="input", cause_id="fanout")
    event["payload"]["trigger_path_id"] = path
    for wire in ("wire_a", "wire_b"):
        lineage_program_wire_queue.defer_event_for_wire(
            lineage_id, source, wire, "shared", event, policy="queue", expires_after_seconds=1)
    trigger_paths.event_settled(path, source, event["id"])
    with lineage_program_runtime._runtime_transaction(lineage_id) as state:
        for wire in state["event_wires"].values():
            wire["pending_events"][0]["expires_at"] = "2025-01-01T00:00:00Z"
    plan = {"event_sources": {"watcher": {"kind": "event_source", "event_type": "event.delivery_expired",
                                           "subject_event_source_id": source}}}
    monkeypatch.setattr(program_backlog, "_compiled_program", lambda _: plan)
    receipts = []

    def notify(lid, watcher, notice, actor, *, cursor, **kwargs):
        occurrence = trigger_paths.begin_event(lid, watcher, notice.to_dict(), cause_kind="external", cause_id=cursor)
        trigger_paths.event_settled(occurrence, watcher, notice.id)
        receipts.append((occurrence, cursor, notice.payload["wire_id"]))
        if len(receipts) == 1:
            raise ConnectionError("reply lost after commit")
        return {"status": "completed"}

    authority = SimpleNamespace(lineage_scope=lambda lid: nullcontext(), read_lineage=lambda *a, **kw: {},
                                ensure_manager=lambda *a: None,
                                event_authority=lambda: SimpleNamespace(dispatch_lineage_program_event=notify))
    with pytest.raises(ConnectionError, match="reply lost"):
        program_backlog.dispatch_expired_deliveries(lineage_id, ACTOR, authority=authority)
    result = program_backlog.dispatch_expired_deliveries(lineage_id, ACTOR, authority=authority)
    assert [r["status"] for r in result] == ["completed", "completed"]
    assert receipts[0] == receipts[1]
    assert receipts[1][0] != receipts[2][0] and receipts[1][1] != receipts[2][1]
    assert {r[2] for r in receipts} == {"wire_a", "wire_b"}
    assert not lineage_program_runtime.read_runtime(lineage_id)["expired_deliveries"]


def test_expiry_claim_survives_process_exit_after_commit(lineage_id):
    """The claiming process dies without a reply. Its durable work survives exactly one takeover."""
    import json
    import os
    import subprocess
    import sys
    from pathlib import Path
    from management_common.runtime_configuration import configuration

    config = configuration()
    assert config.database_namespace and config.database_url == os.environ["PORTAL_POSTGRES_TEST_DSN"]
    event = lineage_primitives.make_event("manual.triggered").to_dict()
    source = "event_source_start"
    path = trigger_paths.begin_event(lineage_id, source, event, cause_kind="input", cause_id="process-loss")
    event["payload"]["trigger_path_id"] = path
    lineage_program_wire_queue.defer_event_for_wire(lineage_id, source, "wire", "cursor", event,
                                                    policy="queue", expires_after_seconds=1)
    trigger_paths.event_settled(path, source, event["id"])
    with lineage_program_runtime._runtime_transaction(lineage_id) as state:
        state["event_wires"]["wire"]["pending_events"][0]["expires_at"] = "2025-01-01T00:00:00Z"
    child = """
import json, os, sys
from management_common.runtime_configuration import RuntimeConfiguration, bind_configuration
url, namespace, lineage_id = json.load(sys.stdin)
bind_configuration(RuntimeConfiguration(database_url=url, database_namespace=namespace,
    local_services=frozenset({'society'}), notifications_enabled=False, watch_filesystem=False))
from management_portal.society_service.lineage import program_wire_queue
assert len(program_wire_queue.claim_expired_deliveries(lineage_id)) == 1
os._exit(73)
"""
    result = subprocess.run([sys.executable, "-B", "-c", child], cwd=Path(__file__).resolve().parents[3],
                            input=json.dumps([config.database_url, config.database_namespace, lineage_id]),
                            text=True, timeout=30, check=False)
    assert result.returncode == 73
    assert not lineage_program_wire_queue.claim_expired_deliveries(lineage_id)
    with lineage_program_runtime._runtime_transaction(lineage_id) as state:
        notice, = state["expired_deliveries"]
        old_token = notice["dispatch_token"]
        notice["dispatch_started_at"] = "2025-01-01T00:00:00Z"
    retry = lineage_program_wire_queue.claim_expired_deliveries(lineage_id)
    assert len(retry) == 1 and retry[0]["dispatch_token"] != old_token
    assert retry[0]["event"]["id"] == event["id"]
    lineage_program_wire_queue.finish_expired_deliveries(lineage_id, retry, 1)
    assert not lineage_program_wire_queue.claim_expired_deliveries(lineage_id)
