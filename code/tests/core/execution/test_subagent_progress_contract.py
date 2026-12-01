"""The two native adapters preserve their shared progress event envelope.

:module: execution.service
"""
import pytest

from management_portal.execution.providers.dsh_subagent_cards import DshSubagentCards
from management_portal.execution.providers.opencode_client import OpenCodeSubagentCards


@pytest.mark.parametrize(("adapter", "tool"), [
    (DshSubagentCards, "subagent"),
    (OpenCodeSubagentCards, "task"),
], ids=["dsh", "opencode"])
def test_subagent_progress_envelope_order_and_terminal_replay(adapter, tool):
    """Provider 的进度与失败卡片保留父线程、轮次及调用身份；断开后可补终态。"""
    cards = adapter("parent")
    assert cards.observe({"method": "turn/started", "params": {"turnId": "turn"}}) == []
    item = {"type": "dynamicToolCall", "tool": tool, "id": "call"}
    started = {"method": "item/started", "params": {"turnId": "turn", "item": item}}
    child = {"method": "subagent/event", "params": {
        "parentToolUseId": "call", "traceKey": "child",
        "event": {"method": "item/completed", "params": {"item": {"type": "agentMessage", "text": "阶段"}}},
    }}
    failed = {"method": "item/completed", "params": {"turnId": "turn",
        "item": {**item, "success": False, "status": "failed", "output": "失败"},
    }}
    def envelope(event):
        params = event["params"]
        run = params["item"]["run"]
        return (event["method"], params["threadId"], params["turnId"], params["item"]["type"],
                params["item"]["id"], run["turn_id"], run["status"], run["result"])

    events = [event for raw in (started, child, failed) for event in cards.observe(raw)]
    assert [envelope(event) for event in events] == [
        ("subagent/progress", "parent", "turn", "subagentRun", "subagent-run:call:live", "turn", "running", ""),
        ("subagent/progress", "parent", "turn", "subagentRun", "subagent-run:call:live", "turn", "running", ""),
        ("item/completed", "parent", "turn", "subagentRun", "subagent-run:call:call", "turn", "failed", "失败"),
    ]
    assert events[1]["params"]["item"]["run"]["trace_ref"] == "child"
    assert cards.observe(child) == []
    # Both paths re-emit the same card identity when a terminal frame is replayed.
    assert list(map(envelope, cards.observe(failed))) == [envelope(events[-1])]
    assert list(map(envelope, adapter("parent").observe(failed))) == [envelope(events[-1])]
