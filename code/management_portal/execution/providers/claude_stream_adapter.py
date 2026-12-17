"""Translate Claude SDK stream messages into Portal subagent events and cards."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from claude_agent_sdk import (
    AssistantMessage, ServerToolResultBlock, ServerToolUseBlock, TextBlock, ThinkingBlock,
    ToolResultBlock, ToolUseBlock, UserMessage,
)
from management_portal.execution.providers import claude_subagent_tasks

if TYPE_CHECKING:
    from .claude_code_daemon import SessionHandle


def _tool_result_failed(block: ToolResultBlock | ServerToolResultBlock) -> bool:
    if isinstance(block, ToolResultBlock):
        return bool(block.is_error)
    content = block.content
    return bool(content.get("is_error") or content.get("error_code")
                or str(content.get("type") or "").endswith("_error"))
def _subagent_events(message: AssistantMessage | UserMessage, turn_id: str, index: int) -> list[dict[str, Any]]:
    """Route SDK child events while they arrive, outside the parent's output."""
    parent = str(message.parent_tool_use_id or "")
    if not parent:
        return []
    message_id = str(getattr(message, "uuid", None) or f"{turn_id}:{index}")
    events: list[dict[str, Any]] = []
    blocks = message.content if isinstance(message.content, list) else [TextBlock(text=message.content)]
    for block_index, block in enumerate(blocks):
        item_id = f"{message_id}:{block_index}"
        method = "item/completed"
        if isinstance(block, TextBlock):
            item = {"id": item_id, "type": "agentMessage" if isinstance(message, AssistantMessage) else "userMessage",
                    "phase": "commentary", "text": block.text}
        elif isinstance(block, ThinkingBlock):
            item = {"id": item_id, "type": "reasoning", "thinking": block.thinking, "signature": block.signature}
        elif isinstance(block, (ToolUseBlock, ServerToolUseBlock)):
            method = "item/started"
            item = {"id": block.id, "type": "toolCall", "name": block.name, "input": block.input}
        elif isinstance(block, (ToolResultBlock, ServerToolResultBlock)):
            item = {"id": block.tool_use_id, "type": "toolCall", "output": block.content,
                    "status": "failed" if _tool_result_failed(block) else "completed", "error": _tool_result_failed(block)}
        else:
            continue
        events.append({"method": "subagent/event", "params": {
            "parentToolUseId": parent, "traceKey": parent,
            "event": {"method": method, "params": {"turnId": turn_id, "item": item}},
        }})
    return events
def _message_text(content: object) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for block in content if isinstance(content, list) else []:
        text = block.text if isinstance(block, TextBlock) else block.get("text") if isinstance(block, dict) else None
        if isinstance(text, str):
            parts.append(text)
    return "\n".join(parts)
def _async_launched(outcome: object) -> bool:
    return isinstance(outcome, dict) and (outcome.get("isAsync") or outcome.get("status") == "async_launched")
def _subagents_in_background(handle: "SessionHandle", message: UserMessage) -> list[str]:
    """The runs this message tells the model went on in the background.

    An Agent call that does not set ``run_in_background`` may still run in the
    background (the CLI's default); its result is the launch, not the run's end.
    """

    if not _async_launched(message.tool_use_result):
        return []
    launched = []
    for block in message.content if isinstance(message.content, list) else []:
        if isinstance(block, ToolResultBlock) and handle.subagent_runs.knows(block.tool_use_id):
            handle.subagent_runs.in_background(block.tool_use_id)
            launched.append(block.tool_use_id)
    return launched
def _subagent_cards(handle: "SessionHandle", message: UserMessage, turn_id: str) -> list[dict[str, Any]]:
    """The cards of the subagent runs whose result this message gives the model.

    A run in the foreground ends with its Agent call's result; Claude Code
    tells a run in the background ended with a task notification, which the
    CLI replays as a user message when the model takes it.
    """

    runs = handle.subagent_runs
    end_id = str(getattr(message, "uuid", None) or "")
    cards = []
    for block in message.content if isinstance(message.content, list) else []:
        if not isinstance(block, ToolResultBlock) or not runs.knows(block.tool_use_id):
            continue
        outcome = message.tool_use_result if isinstance(message.tool_use_result, dict) else {}
        if _async_launched(outcome):
            continue
        runs.report_usage(block.tool_use_id, claude_subagent_tasks.agent_result_usage(outcome))
        handle.subagent_tasks.pop(block.tool_use_id, None)
        handle.subagent_stops.discard(block.tool_use_id)
        card = runs.finish(
            block.tool_use_id, status="failed" if block.is_error else str(outcome.get("status") or "completed"),
            result=_message_text(outcome.get("content")), end_id=end_id, turn_id=turn_id,
        )
        cards.append(card)
    text = _message_text(message.content)
    for notice in text.split("<task-notification>")[1:]:
        tool_use_id = claude_subagent_tasks.tag(notice, "tool-use-id")
        if runs.knows(tool_use_id) and not claude_subagent_tasks.already_notified(handle, claude_subagent_tasks.tag(notice, "task-id")):
            runs.report_usage(tool_use_id, claude_subagent_tasks.notice_usage(notice))
            handle.subagent_tasks.pop(tool_use_id, None)
            handle.subagent_stops.discard(tool_use_id)
            cards.append(runs.finish(
                tool_use_id, status=claude_subagent_tasks.tag(notice, "status") or "completed", result=claude_subagent_tasks.tag(notice, "result"),
                end_id=end_id or claude_subagent_tasks.tag(notice, "task-id"), turn_id=turn_id,
            ))
    return [card for card in cards if card is not None]
def _notified_runs(message: object) -> list[str]:
    """The Agent call ids of the runs whose task notification this user message replays to the model."""

    if not isinstance(message, UserMessage):
        return []
    notices = _message_text(message.content).split("<task-notification>")[1:]
    return [call for call in (claude_subagent_tasks.tag(notice, "tool-use-id") for notice in notices) if call]
