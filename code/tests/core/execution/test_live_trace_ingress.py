"""Provider events are persisted during a turn, with no second ingestion source.

:module: execution.persistence
:importance: P1
:design: decision_b1ab45c4b3ec
"""
from tests.support.live_trace_ingress_test_support import _emit
import pytest
from management_portal.execution.agent_data.data_output_capture import live_tool_segment_id
from management_portal.execution.agent_data.data_store import stable_segment_id
from management_portal.execution.agent_data.data_segments import SegmentIdentityConflict
from tests.support.agent_data_projection_test_support import _deliver_captured_message, capture_reply

from tests.support.live_trace_support import AGENT, _turn
from management_portal.execution.control_messages import HARNESS_CONTROL_EVENT, report_harness_control
from management_portal.execution.recovery_messages import RECOVERY_INPUT_EVENT, recovery_input_message, stamp_recovery_input



def _steps(store, agent_id, tool_use_id):
    """The steps a subagent took: the Segments of its own trace."""
    return store.read_sequence(store.trace_sequence_id(store.subagent_id(agent_id, tool_use_id)))["segments"]



def _captured_model_ids(store, request):
    with store.database.read() as connection:
        return {str(row["segment_id"]) for row in connection.execute(
            "SELECT segment_id FROM segments WHERE execution_id=%s AND segment_type='model'",
            (request.execution_id,),
        ).fetchall()}


@pytest.mark.parametrize("kind", ["message", "reasoning", "tool"])
def test_idless_message_replay_and_distinct_reasoning_and_tool_observations(kind):
    """同轮无 ID 同文消息重放共用身份，思考和工具保留各次观察。
    """
    store, projector, request, _ = _turn("codex")
    item = {
        "message": {"type": "agentMessage", "text": "same"},
        "reasoning": {"type": "reasoning", "summary": ["same"]},
        "tool": {"type": "toolCall", "name": "Read", "input": "same", "output": "same", "status": "completed"},
    }[kind]
    before = set(store.sequence_segment_ids(store.trace_sequence_id(request.agent_id)))
    if kind == "message":
        from management_portal.execution.backend_contracts import BackendContext

        context = BackendContext(
            emit_event=lambda *_: None, cancellation_requested=lambda: False, set_interrupt_target=lambda *_: None,
            provider_event_observer=lambda provider, session, route, event: projector.observe(
                provider=provider, backend_session_id=session, backend_route_id=route,
                execution_id=request.execution_id, event=event),
        )
        for _ in range(2):
            context.observe_provider_event({"method": "item/completed", "params": {"turnId": "turn", "item": item}},
                                           provider="codex", backend_session_id="thread-native", backend_route_id="one")
        assert set(store.sequence_segment_ids(store.trace_sequence_id(request.agent_id))) == before
        segment_id, = _captured_model_ids(store, request)
        assert store.segment(segment_id)["content"] == "same"
        return
    _emit(projector, request, item)
    _emit(projector, request, item)
    rows = [r for r in store.read_sequence(store.trace_sequence_id(request.agent_id))["segments"] if r["segment_id"] not in before]
    assert len(rows) == 2
    assert rows[0]["segment_id"] != rows[1]["segment_id"]
    if kind != "tool":
        assert rows[0]["content_ref"] == rows[1]["content_ref"]


@pytest.mark.parametrize("kind", ["message", "reasoning", "tool"])
def test_conflicting_event_identity_is_rejected_in_the_same_running_turn(kind):
    """运行中相同 ID 内容冲突被拒绝

    重复事件校验正文与元数据，内存缓存不能跳过不可变约束。
    """
    store, projector, request, _ = _turn("codex")
    item, field = {
        "message": ({"type": "agentMessage", "text": "same"}, "text"),
        "reasoning": ({"type": "reasoning", "summary": ["same"]}, "summary"),
        "tool": ({"type": "toolCall", "name": "Read", "input": "same", "output": "same", "status": "completed"}, "output"),
    }[kind]
    item["id"] = "stable-event"
    _emit(projector, request, item)
    before = store.read_sequence(store.trace_sequence_id(request.agent_id))["segments"]
    with pytest.raises(SegmentIdentityConflict):
        _emit(projector, request, {**item, field: ["changed"] if kind == "reasoning" else "changed"})
    assert store.read_sequence(store.trace_sequence_id(request.agent_id))["segments"] == before


def test_rejected_segment_leaves_no_unreferenced_payload():
    """被拒绝的 Segment 不留下没有引用的正文

    内容冲突或 metadata 含禁用字段时，即使调用方捕获异常后提交事务，
    payloads 里也不出现没有 Segment 引用的行。
    """
    from management_portal.execution.agent_data.data_segments import insert_segment

    store, _, request, _ = _turn("codex")
    common = dict(
        segment_type="model", started_at="2026-01-01T00:00:00Z", finished_at="2026-01-01T00:00:01Z",
        status="completed", created_by_actor_ref=request.agent_id, performed_by_actor_ref=request.agent_id,
        content_type="text/plain; charset=utf-8", created_by_agent_id=request.agent_id, execution_id="",
    )

    def attempt(connection):
        insert_segment(connection, segment_id="segment_kept", content="first", metadata={}, **common)
        with pytest.raises(SegmentIdentityConflict):
            insert_segment(connection, segment_id="segment_kept", content="second", metadata={}, **common)
        with pytest.raises(ValueError):
            insert_segment(connection, segment_id="segment_rejected", content="third",
                           metadata={"native_id": "n"}, **common)

    store.database.write(attempt)
    with store.database.read() as connection:
        unreferenced = connection.execute(
            "SELECT count(*) AS n FROM payloads p "
            "WHERE NOT EXISTS (SELECT 1 FROM segments s WHERE s.payload_key=p.payload_key)"
        ).fetchone()["n"]
    assert unreferenced == 0


def test_turn_snapshot_replay_keeps_the_live_tool_record():
    """接手后的快照重放保留实时工具记录

    Worker 接手运行中的轮次后按快照补投已完成的条目，快照里的长命令输出被截短。
    上一个 Worker 实时记下的工具记录保留，补投视为已送达，不再按内容冲突反复失败。
    """
    store, projector, request, _ = _turn("codex")
    live = {"id": "exec-long", "type": "commandExecution", "command": "rg pattern", "status": "completed",
            "exitCode": 0, "aggregatedOutput": "match\n" * 40000}
    _emit(projector, request, live)
    segment_id = live_tool_segment_id(request.execution_id, "exec-long")
    recorded = store.segment(segment_id)
    before = store.read_sequence(store.trace_sequence_id(request.agent_id))["segments"]
    snapshot = {"method": "item/completed", "origin": "turn_snapshot", "params": {
        "turnId": "turn", "item": {**live, "aggregatedOutput": "match\n" * 100}}}
    projector.observe(provider=request.provider, backend_route_id="one", backend_session_id="thread-native",
                      execution_id=request.execution_id, event=snapshot)
    assert store.segment(segment_id) == recorded
    assert store.read_sequence(store.trace_sequence_id(request.agent_id))["segments"] == before


@pytest.mark.parametrize("provider", ["codex", "claude", "kimi", "dsh"])
def test_completed_events_persist_before_turn_end_and_equal_text_keeps_occurrences(provider):
    """运行期间单入口采集与子轨迹隔离"""
    store, projector, request, _ = _turn(provider)
    for item_id in ("first", "second", "first"):
        _emit(projector, request, {"id": item_id, "type": "agentMessage", "text": "checked", "phase": "commentary"})
        segment_id = stable_segment_id("provider-model", request.execution_id, item_id)
        _deliver_captured_message(store, request.agent_id, segment_id)
    rows = [r for r in store.read_sequence(store.trace_sequence_id(request.agent_id))["segments"] if r["segment_type"] == "model"]
    assert len(rows) == 2
    assert rows[0]["segment_id"] != rows[1]["segment_id"]
    assert rows[0]["content_ref"] == rows[1]["content_ref"]
    assert all("native_id" not in r["metadata"] for r in rows)
    assert store.execution(request.execution_id)["status"] == "running"


def test_progress_and_unfinished_tools_are_not_fabricated_at_turn_end():
    """运行期间单入口采集与子轨迹隔离"""
    store, projector, request, _ = _turn("kimi")
    projector.observe(provider="kimi", backend_route_id="", backend_session_id="thread-native",
                      execution_id=request.execution_id, event={"type": "event_msg", "payload": {
                          "type": "agent_message", "update_id": "snapshot", "message": "partial", "replace_previous": True,
                      }})
    _emit(projector, request, {"id": "tool", "type": "toolCall", "name": "Read", "input": "a.py"}, method="item/started")
    _emit(projector, request, {"id": "tool", "type": "toolCall", "status": "unknown"})
    final_segment_id = capture_reply(projector, request, "reply-item", "done")
    assert projector.complete(execution_id=request.execution_id, backend_session_id="thread-native", backend_route_id="",
                                          turn_id="turn") == ""
    _deliver_captured_message(store, request.agent_id, final_segment_id)
    rows = store.read_sequence(store.trace_sequence_id(request.agent_id))["segments"]
    assert not any(r["segment_type"] == "tool" for r in rows)
    assert [r["content"] for r in rows if r["segment_type"] == "model"] == ["done"]


@pytest.mark.parametrize("provider", ["codex", "claude", "kimi"])
def test_child_events_share_writer_but_never_enter_parent_context(provider):
    """运行期间单入口采集与子轨迹隔离"""
    store, projector, request, session_ref = _turn(provider)
    # The root's spawning call proves the parent of both child traces.
    _emit(projector, request, {"id": "spawn", "type": "toolCall", "name": "Agent", "input": {}}, method="item/started")
    for child in ("spawn/a", "spawn/b"):
        _emit(projector, request, {"id": "input", "type": "userMessage", "text": "inspect"}, child=child)
        _emit(projector, request, {"id": "text", "type": "agentMessage", "text": "child output"}, child=child)
        _emit(projector, request, {"id": "reason", "type": "reasoning", "summary": ["child reasoning"]}, child=child)
        _emit(projector, request, {"id": "tool", "type": "toolCall", "name": "Read", "input": "a.py"}, method="item/started", child=child)
        _emit(projector, request, {"id": "tool", "type": "toolCall", "output": "file", "status": "completed"}, child=child)
    a, b = (_steps(store, request.agent_id, child) for child in ("spawn/a", "spawn/b"))
    assert [r["segment_type"] for r in a] == ["input", "model", "model", "tool"]
    assert len(b) == len(a)
    ids_a, ids_b = ({r["segment_id"] for r in rows} for rows in (a, b))
    assert ids_a.isdisjoint(ids_b)
    assert (ids_a | ids_b).isdisjoint(store.session_context_ids(session_ref))
    assert store.read_chat_messages(request.agent_id) == []
    assert all("native_id" not in r["metadata"] for r in a + b)


def test_sdk_child_messages_are_routed_live_without_file_reads():
    """运行期间单入口采集与子轨迹隔离"""
    from tests.support.claude_sdk_support import load_claude_module
    daemon = load_claude_module("claude_code_daemon")
    AssistantMessage, TextBlock, ThinkingBlock, ToolUseBlock, UserMessage, ToolResultBlock = (
        getattr(daemon, name) for name in ("AssistantMessage", "TextBlock", "ThinkingBlock", "ToolUseBlock", "UserMessage", "ToolResultBlock")
    )
    _subagent_events = daemon._subagent_events

    store, projector, request, _ = _turn("claude")
    # The root's Agent call proves the parent of the child trace.
    projector.observe(provider="claude", backend_route_id="one", backend_session_id="thread-native",
                      execution_id=request.execution_id,
                      event=daemon._tool_call_event(ToolUseBlock(id="spawn", name="Agent", input={})))
    messages = [
        AssistantMessage(model="test", content=[TextBlock(text="child"), ThinkingBlock(thinking="thinking", signature="sig"),
                                                ToolUseBlock(id="call", name="Read", input={"path": "a"})], parent_tool_use_id="spawn"),
        UserMessage(content=[ToolResultBlock(tool_use_id="call", content="ok")], parent_tool_use_id="spawn"),
    ]
    for index, message in enumerate(messages):
        for event in _subagent_events(message, "turn", index):
            projector.observe(provider="claude", backend_route_id="one", backend_session_id="thread-native",
                              execution_id=request.execution_id, event=event)
    steps = _steps(store, request.agent_id, "spawn")
    assert [r["segment_type"] for r in steps] == ["model", "model", "tool"]
    assert steps[-1]["content"]["result"]["output"] == "ok"
    assert not any(r["metadata"].get("subagent") for r in store.read_sequence(store.trace_sequence_id(request.agent_id))["segments"])


def test_harness_reminders_and_recovery_input_are_what_the_session_received() -> None:
    """Harness 提醒和恢复输入算会话收到的内容

    一轮进行中送达的 Harness 提醒记为轨迹中的一段，恢复执行发出的输入（continue）也计入会话 context；Provider 记录中同样的输入不再重复记录。Worker 交接后检查点从 1 重新编号时，同一 control_id 的不同正文各记一段，同一提醒重复送达只记一次。
    """
    store, projector, request, session_ref = _turn()
    events: list[tuple[str, dict]] = []

    class _Context:
        def emit(self, event_type: str, details: dict) -> None:
            events.append((event_type, details))
            projector.observe_runtime_event(request.execution_id, event_type, details)

    report_harness_control(_Context(), {
        "control_id": "native-checkpoint-1", "reason": "tool_call_checkpoint",
        "input": [{"type": "text", "text": "<agent-harness-runtime-checkpoint>check</agent-harness-runtime-checkpoint>"}],
        "metadata": {"kind": "safety"},
    })
    assert [event for event, _ in events] == [HARNESS_CONTROL_EVENT]
    details = stamp_recovery_input(request.execution_id, {
        "provider": "claude", "reason": "worker_handover", "prompt": "continue",
        "input_delivery": "continued", "turn_id": "turn-1",
    })
    projector.observe_runtime_event(request.execution_id, RECOVERY_INPUT_EVENT, details)
    recovery_message = recovery_input_message(details, execution_id=request.execution_id)
    assert recovery_message is not None
    store.project_chat_message(AGENT, recovery_message)

    context = store.read_sequence(store.trace_sequence_id(AGENT))["segments"]
    control = next(item for item in context if item["metadata"].get("kind") == "harness_control")
    recovery = next(item for item in context if (item["metadata"].get("message") or {}).get("harness_input"))
    held = store.session_context_ids(session_ref)
    assert control["segment_id"] in held and recovery["segment_id"] in held

    # After a handover the next Worker's governor numbers its checkpoints from 1 again:
    # the same control id with other text is another reminder, and the same one again is not.
    later = {
        "control_id": "native-checkpoint-1", "reason": "tool_call_checkpoint",
        "input": [{"type": "text", "text": "<agent-harness-runtime-checkpoint>later</agent-harness-runtime-checkpoint>"}],
        "metadata": {"kind": "safety"},
    }
    report_harness_control(_Context(), later)
    report_harness_control(_Context(), later)
    context = store.read_sequence(store.trace_sequence_id(AGENT))["segments"]
    assert [item["content"] for item in context if item["metadata"].get("kind") == "harness_control"] == [
        "<agent-harness-runtime-checkpoint>check</agent-harness-runtime-checkpoint>",
        "<agent-harness-runtime-checkpoint>later</agent-harness-runtime-checkpoint>",
    ]
