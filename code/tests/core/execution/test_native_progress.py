"""End-to-end projection of native authors' progress into chat and activity.

:module: execution.service
"""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from management_portal.execution.backend_contracts import BackendContext
from management_portal.execution.event_projection import project_events
from management_portal.execution.native.socket_backend import NativeTurnRun


def run_events(tmp_path, provider, *events):
    seen, activity = [], []
    context = BackendContext(emit_event=lambda kind, data: activity.append(data) if kind == "provider_event" else None,
                             cancellation_requested=lambda: False, set_interrupt_target=Mock(),
                             provider_event_observer=lambda p, s, r, e: seen.append(e))
    request = SimpleNamespace(operation="turn", cwd=str(tmp_path), execution_id="exec", runtime_options={})
    invocation = SimpleNamespace(request=request, session=SimpleNamespace(backend_session_id="s"),
                                 provider_event_processor=None, recovery_checkpoint={})
    backend = Mock(provider_id=provider, marks_answer_phases=provider not in {"opencode", "dsh"},
                   uses_checkpoint_turn_id=False)
    backend.prepare_turn_tools.return_value = ([], None)
    run = NativeTurnRun(backend, invocation, context, route_id="route", session_key="session", media_options={})
    for event in events:
        run.observe_event(event)
    def messages(stream):
        return [(m["text"], m["phase"]) for m in project_events(stream, "exec")["outputs"]]
    assert messages(seen) == messages(activity)
    return messages(seen), seen


def item(method="item/started", **values):
    return {"method": method, "params": {"threadId": "s", "turnId": "exec", "item": values}}


@pytest.mark.parametrize(("provider", "name", "title"), [
    ("claude", "TodoWrite", "activeForm"), ("kimi", "TodoList", "title"),
    ("opencode", "todowrite", "content"), ("dsh", "todo_write", "content"),
])
def test_active_step_is_commentary_once_and_preserves_tool(tmp_path, provider, name, title):
    args = {"todos": [{title: "Next", "status": "pending"}, {title: "Checking", "status": "in_progress"},
                      {title: "Done", "status": "completed"}]}
    if provider == "claude":
        call = {"type": "response_item", "payload": {"type": "function_call", "call_id": "a",
                                                     "name": name, "arguments": args}}
    elif provider == "kimi":
        call = item("item/completed", id="a", type="toolCall", name=name, input=args, status="completed")
    else:
        call = item(id="a", type="dynamicToolCall", tool=name,
                    arguments=json.dumps(args) if provider == "dsh" else args)
    messages, seen = run_events(tmp_path, provider, call, call,
                                item("item/completed", id="final", type="agentMessage", phase="final_answer", text="OK"))
    assert messages == [("Checking", "commentary"), ("OK", "final_answer")]
    assert call in seen


@pytest.mark.parametrize("provider", ["claude", "kimi", "opencode"])
def test_command_summary_and_raw_activity_are_separate(tmp_path, provider):
    args = {"command": "wc -l sample.txt", "description": "Counting rows"}
    call = {"claude": item(type="commandExecution", id="a", **args),
            "kimi": item(type="toolCall", id="a", name="Bash", input=args),
            "opencode": item(type="dynamicToolCall", id="a", tool="bash", arguments=args)}[provider]
    messages, seen = run_events(tmp_path, provider, call, item("item/completed", id="a", type="commandExecution",
                                                              aggregatedOutput="tool result"))
    assert messages == [("Counting rows", "commentary")]
    assert call in seen


def test_only_new_parallel_steps_and_no_foreign_tool_text(tmp_path):
    def todo(key, titles, **extra):
        return item(id=key, type="dynamicToolCall", tool="todo_write",
                    arguments={"todos": [{"status": "in_progress", "content": t} for t in titles]}, **extra)
    messages, _ = run_events(tmp_path, "dsh", todo("a", ["A", "B"]), todo("b", ["B", "C"]),
                             todo("c", ["MCP"], namespace="portal"), todo("d", ["failed"], status="failed"),
                             {"method": "subagent/event", "params": {"event": todo("e", ["child"])}})
    assert messages == [(t, "commentary") for t in "ABC"]


def test_command_summary_can_arrive_late_and_must_not_echo_a_command_or_an_answer(tmp_path):
    def bash(key, text="", method="item/started", **extra):
        return item(method, id=key, type="dynamicToolCall", tool="bash",
                    arguments={"command": "pwd", "description": text}, **extra)

    def reply(key, text):
        return item("item/completed", id=key, type="agentMessage", text=text)

    messages, seen = run_events(
        tmp_path, "opencode",
        reply("first", "Checking"), bash("a", "Checking"),
        bash("b"), bash("b", "Counting", "item/completed"), bash("b", "duplicate"),
        bash("c", "pwd"), bash("d", "hidden", namespace="portal"), bash("e", "failed", success=False),
        reply("last", "Done"), {"method": "turn/completed", "params": {"turn": {"status": "completed"}}},
    )
    assert messages == [("Checking", "commentary"), ("Counting", "commentary"), ("Done", "final_answer")]
    assert seen.index(bash("a", "Checking")) < seen.index(bash("b"))


def test_only_public_claude_step_fields_and_no_recipient_summary(tmp_path):
    def call(key, name, **args):
        return {"type": "response_item", "payload": {"type": "function_call", "call_id": key,
                                                      "name": name, "arguments": args}}

    messages, _ = run_events(
        tmp_path, "claude",
        call("a", "TaskUpdate", status="in_progress", activeForm="Reading", description="detail"),
        call("b", "TaskUpdate", status="in_progress", subject="Writing"),
        call("c", "TaskUpdate", status="completed", subject="Other"),
        call("d", "SendMessage", summary="for recipient"),
        call("e", "TodoWrite", todos=[{"status": "in_progress", "content": "Checking"}]),
        item("item/completed", id="thought", type="reasoning", text="hidden"),
    )
    assert messages == [(text, "commentary") for text in ("Reading", "Writing", "Checking")]


def test_kimi_live_progress_precedes_tool_and_transcript_does_not_repeat_it(tmp_path):
    args = {"todos": [{"status": "in_progress", "title": "Checking files"}]}
    start = item(id="call", type="toolCall", name="TodoList", input=args, status="running")
    end = item("item/completed", id="call", type="toolCall", name="TodoList", input=args, status="completed")
    messages, seen = run_events(tmp_path, "kimi", start, end)
    assert messages == [("Checking files", "commentary")]
    assert seen[0]["params"]["item"]["phase"] == "commentary"
    assert seen[1:] == [start, end]
