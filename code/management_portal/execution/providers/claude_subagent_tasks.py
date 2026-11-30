"""Interpret Claude CLI task lifecycle and usage for subagent cards."""
from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Mapping

if TYPE_CHECKING:
    from claude_agent_sdk import SystemMessage
    from .claude_code_daemon import SessionHandle


def tag(text: str, name: str) -> str:
    start = text.find(f"<{name}>")
    end = text.find(f"</{name}>", start + 1)
    return text[start + len(name) + 2:end].strip() if start >= 0 and end > start else ""


def agent_result_usage(outcome: Mapping[str, Any]) -> dict[str, Any]:
    """The token use an Agent call's result reports for its run."""

    usage = outcome.get("usage") if isinstance(outcome.get("usage"), Mapping) else {}
    return {
        "total_tokens": outcome.get("totalTokens"),
        "input_tokens": int(usage.get("input_tokens") or 0) + int(usage.get("cache_creation_input_tokens") or 0)
        + int(usage.get("cache_read_input_tokens") or 0),
        "cached_input_tokens": usage.get("cache_read_input_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "tool_uses": outcome.get("totalToolUseCount"),
    }


_NOTICE_USAGE_NAMES = {"total_tokens": "total_tokens", "subagent_tokens": "total_tokens", "tool_uses": "tool_uses"}


def notice_usage(notice: str) -> dict[str, Any]:
    """The ``<usage>`` of a task notification.

    The CLI writes it as child tags, ``<subagent_tokens>1234</subagent_tokens>``;
    older ones wrote ``total_tokens: 1234`` lines.
    """

    block = tag(notice, "usage")
    usage: dict[str, Any] = {}
    for name, value in re.findall(r"<(\w+)>\s*(\d+)\s*</\1>", block):
        if name in _NOTICE_USAGE_NAMES:
            usage[_NOTICE_USAGE_NAMES[name]] = int(value)
    for line in block.splitlines():
        name, _, value = line.partition(":")
        if name.strip() in _NOTICE_USAGE_NAMES and value.strip().isdigit():
            usage.setdefault(_NOTICE_USAGE_NAMES[name.strip()], int(value.strip()))
    return usage


def observe_subagent_task(handle: "SessionHandle", message: SystemMessage) -> str:
    """Follow the CLI's task of a subagent run; the run's Agent call id when its card changed."""

    data = message.data if isinstance(message.data, Mapping) else {}
    tool_use_id = str(data.get("tool_use_id") or "")
    if message.subtype not in {"task_started", "task_progress", "task_notification"} or not handle.subagent_runs.knows(tool_use_id):
        return ""
    if data.get("task_id"):
        handle.subagent_tasks[tool_use_id] = str(data["task_id"])
    if message.subtype == "task_started":
        # Again when the model resumes the run, which then ends again.
        handle.subagent_runs.mark_running(tool_use_id)
        handle.subagent_notified.discard(str(data.get("task_id") or ""))
    if isinstance(data.get("usage"), Mapping):
        handle.subagent_runs.report_usage(tool_use_id, data["usage"])
    return tool_use_id


_TASK_ENDS = {"completed", "failed", "stopped", "killed"}


def _ended_subagent_task(handle: "SessionHandle", message: SystemMessage) -> str:
    """The Agent call id of the run whose CLI task this message says ended, or ``""``.

    The run's work is over, so it no longer holds its turn open.
    """

    data = message.data if isinstance(message.data, Mapping) else {}
    patch = data.get("patch") if isinstance(data.get("patch"), Mapping) else {}
    if message.subtype not in {"task_notification", "task_updated"} or str(data.get("status") or patch.get("status") or "") not in _TASK_ENDS:
        return ""
    task_id = str(data.get("task_id") or "")
    tool_use_id = str(data.get("tool_use_id") or "") or next(
        (call for call, task in handle.subagent_tasks.items() if task_id and task == task_id), "")
    handle.subagent_runs.mark_running(tool_use_id, False)
    return tool_use_id


def ended_subagent_card(handle: "SessionHandle", message: SystemMessage, turn_id: str) -> dict[str, Any] | None:
    """The card of a run the CLI says its task ended, when no result gives it.

    A run the Chat stopped ends here and is then forgotten, so a later
    notification of the same task does not end it twice.  A run in the
    background ends here with the CLI's task notification: the CLI replays
    the notification to the stream as a user message only when it reaches a
    turn already running, not when the CLI starts a turn of its own for it.
    Its result is then the run's last message.
    """

    data = message.data if isinstance(message.data, Mapping) else {}
    task_id = str(data.get("task_id") or "")
    tool_use_id = _ended_subagent_task(handle, message)
    if not tool_use_id:
        return None
    if tool_use_id in handle.subagent_stops:
        handle.subagent_stops.discard(tool_use_id)
        handle.subagent_tasks.pop(tool_use_id, None)
        card = handle.subagent_runs.finish(tool_use_id, status="stopped", end_id=task_id, turn_id=turn_id)
        handle.subagent_runs.forget(tool_use_id)
        return card
    if message.subtype != "task_notification" or not handle.subagent_runs.ran_in_background(tool_use_id):
        return None
    if already_notified(handle, task_id):
        return None
    status = str(data.get("status") or "completed")
    return handle.subagent_runs.finish(
        tool_use_id, status="stopped" if status == "killed" else status, end_id=task_id, turn_id=turn_id)


def already_notified(handle: "SessionHandle", task_id: str) -> bool:
    """Whether the CLI already told this end of the task (its other telling then gives no card)."""

    if task_id in handle.subagent_notified:
        handle.subagent_notified.discard(task_id)
        return True
    if task_id:
        handle.subagent_notified.add(task_id)
    return False
