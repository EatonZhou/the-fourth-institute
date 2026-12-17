"""Project an Execution's events into its messages and its runtime activity.

An Execution's events are Portal's own (the Execution service's start and
end, the Agent Harness report, a recovery input, a stored activity record)
or a Provider event, which ``provider_event_projection`` hands to the
interpreter of its wire form.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, Iterable

from management_common.message_identity import derived_message_identity
from .harness.activity_card import harness_activity_card
from .message_projection import model_message_id
from .providers.activity_events import _compact_provider_activity_event
from .providers.event_projection import project_provider_event
from .recovery_messages import RECOVERY_INPUT_EVENT, recovery_input_message
from .runtime_details import EventContext, RuntimeDetails, activity_identity, mapping, nonnegative_int


DEFAULT_RUNTIME_DETAIL_LIMIT = 14
_RUNNING_STATUSES = frozenset({"running", "in_progress", "inprogress"})
# The text fields of a stored activity a projection carries over.
_STORED_TEXT_FIELDS = (
    "execution_id",
    "message_phase",
    "turn_id",
    "turn_start_reason",
    "interruption_reason",
    "provider_item_id",
)


def _parse_iso(value: str) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def _stored_activity(event: dict[str, Any], context: EventContext, details: RuntimeDetails) -> None:
    activity = mapping(event.get("activity"))
    kind = str(activity.get("kind") or "").strip()
    title = str(activity.get("title") or "").strip()
    if not kind or not title:
        return
    detail = context.detail(
        kind=kind,
        title=title,
        content=str(activity.get("content") or ""),
        status=str(activity.get("status") or ""),
        phase=str(activity.get("phase") or ""),
    )
    for key in _STORED_TEXT_FIELDS:
        if activity.get(key) not in (None, ""):
            detail[key] = str(activity[key])
    for key, value_type in (("questions", list), ("content_parts", list), ("native_plan", dict)):
        if isinstance(activity.get(key), value_type):
            detail[key] = activity[key]
    stored_id = str(activity.get("id") or "").strip()
    if not stored_id.startswith("runtime-update:"):
        if stored_id:
            detail["id"] = stored_id
        details.add_stored(detail, activity_identity(event))
        return
    update_id = stored_id.removeprefix("runtime-update:")
    if kind != "subagent":
        details.add_update(detail, update_id)
        return
    if isinstance(activity.get("subagent"), dict):
        detail["subagent"] = activity["subagent"]
    details.add_subagent(detail, update_id)


def _harness_input(event: dict[str, Any], context: EventContext, details: RuntimeDetails) -> None:
    # The input a Harness sent to recover the turn: a message of its own.
    report = mapping(event.get("details"))
    continued = str(report.get("input_delivery") or "") == "continued"
    detail = context.at(str(report.get("created_at") or context.created_at)).detail(
        kind="harness_input",
        title="Harness 让 Provider 继续这一轮" if continued else "Harness 把这一轮的输入交给 Provider",
        content=str(report.get("prompt") or ""),
        status="completed",
        turn_id=str(report.get("turn_id") or ""),
    )
    detail["execution_id"] = context.execution_id
    detail["harness_input"] = dict(report)
    details.add(detail)


def _provider_event(event: dict[str, Any], context: EventContext, details: RuntimeDetails) -> None:
    project_provider_event(mapping(event.get("details")), context, details)


def _provider_output(event: dict[str, Any], context: EventContext, details: RuntimeDetails) -> None:
    output = mapping(event.get("details"))
    if not output.get("id"):
        return
    item = {"id": output["id"], "type": "agentMessage", "text": output.get("text"),
            "phase": "final_answer" if output.get("final") else "commentary"}
    activity = _compact_provider_activity_event({
        "method": "item/completed", "params": {"turnId": output.get("turn_id"), "item": item},
    })
    if activity is not None:
        project_provider_event(activity, context, details)


def _service_started(title: str) -> Callable[[dict[str, Any], EventContext, RuntimeDetails], None]:
    def project(event: dict[str, Any], context: EventContext, details: RuntimeDetails) -> None:
        details.add(context.detail(
            kind="started", title=title,
            content=str(mapping(event.get("details")).get("service_type") or ""), status="running",
        ))

    return project


def _history_compaction(event: dict[str, Any], context: EventContext, details: RuntimeDetails) -> None:
    progress = mapping(event.get("details"))
    batch, total = nonnegative_int(progress.get("batch")), nonnegative_int(progress.get("total"))
    status = progress.get("status")
    if 0 < batch <= total and status in {"running", "completed", "failed"}:
        details.add_update(context.detail(kind="compaction", title="Codex 压缩历史上下文",
                                          content=f"第 {batch} / {total} 批", status=status),
                           "history-compaction")


def _service_completed(event: dict[str, Any], context: EventContext, details: RuntimeDetails) -> None:
    details.add(context.detail(kind="completed", title="Completed", status="completed"))


def _harness_completed(event: dict[str, Any], context: EventContext, details: RuntimeDetails) -> None:
    card = harness_activity_card(mapping(event.get("details")), context)
    if card is not None:
        details.add(card)


# Portal's own Execution events by type; an event of any other type is a
# Provider event as it stands.
_EXECUTION_EVENTS = {
    "runtime_activity": _stored_activity,
    "history_compaction": _history_compaction,
    RECOVERY_INPUT_EVENT: _harness_input,
    "provider_event": _provider_event,
    "provider_output": _provider_output,
    "runtime_started": _service_started("Runtime started"),
    "service_started": _service_started("Execution service started"),
    "service_completed": _service_completed,
    "agent_harness_completed": _harness_completed,
}


def _in_scope(
    line_number: int, event: dict[str, Any], *, since_line: int, until_line: int, since: datetime | None,
) -> bool:
    if since_line and line_number <= since_line:
        return False
    if until_line and line_number >= until_line:
        return False
    if since:
        created = _parse_iso(str(event.get("timestamp") or event.get("created_at") or ""))
        if created and created <= since:
            return False
    return True


def runtime_details_from_objects(
    objects: Iterable[tuple[int, dict[str, Any]]],
    *,
    include_updates: bool = False,
    execution_id: str = "",
    since_line: int = 0,
    until_line: int = 0,
    since_iso: str = "",
    limit: int = DEFAULT_RUNTIME_DETAIL_LIMIT,
) -> list[dict[str, Any]]:
    """Normalize known Provider/Execution events without presentation truncation.

    Unknown event types and methods are intentionally ignored. This function
    never invents a generic activity row for an unrecognized event.
    """

    since = _parse_iso(since_iso)
    details = RuntimeDetails(include_updates=include_updates)
    for line_number, event in objects:
        if not isinstance(event, dict) or not _in_scope(
            line_number, event, since_line=since_line, until_line=until_line, since=since,
        ):
            continue
        context = EventContext(
            line_number=line_number,
            created_at=str(event.get("timestamp") or event.get("created_at") or ""),
            execution_id=str(event.get("execution_id") or execution_id or "").strip(),
        )
        project = _EXECUTION_EVENTS.get(str(event.get("type") or ""), project_provider_event)
        project(event, context, details)
    shown = details.rows()
    return last_runtime_details(shown, limit) if limit and limit > 0 else shown


def _keeps_place(detail: dict[str, Any]) -> bool:
    """A running subagent or native plan stays in view outside the recent window."""

    if detail.get("kind") == "subagent":
        return detail.get("status") == "running"
    return (
        detail.get("kind") == "plan" and detail.get("status") == "running"
        and isinstance(detail.get("native_plan"), dict)
    )


def last_runtime_details(details: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Keep running cards in view even when tool activity fills the recent window."""

    return [detail for detail in details[:-limit] if _keeps_place(detail)] + details[-limit:]


def _execution_output(detail: dict[str, Any], *, execution_id: str = "") -> dict[str, Any] | None:
    """The message a runtime detail carries; ``None`` for activity."""

    execution_id = str(detail.get("execution_id") or execution_id or "")
    kind = str(detail.get("kind") or "").strip().lower()
    if kind == "harness_input":
        message = recovery_input_message(detail.get("harness_input") or {}, execution_id=execution_id)
        return {
            "output_id": message["message_id"],
            "role": "system",
            "created_at": message["created_at"],
            "text": detail["content"],
            "message": message,
            "execution_id": str(message.get("execution_id") or ""),
        } if message else None
    if kind != "update":
        return None
    content = str(detail.get("content") or "").strip()
    status = str(detail.get("status") or "").strip().lower()
    questions = detail.get("questions") or []
    parts = detail.get("content_parts") or []
    if (not content and not questions and not parts) or status in _RUNNING_STATUSES:
        return None
    detail_id = str(detail.get("id") or "").strip()
    phase = str(detail.get("message_phase") or "").strip()
    if not phase and status in {"commentary", "final_answer"}:
        phase = status
    if questions:
        phase = "async"
    provider_item = str(detail.get("provider_item_id") or "")
    if not provider_item and detail_id.startswith("runtime-update:"):
        provider_item = detail_id.removeprefix("runtime-update:")
    # Historical activity rows may have only their recorded detail identity.
    output_id = model_message_id(execution_id, provider_item) if provider_item else derived_message_identity(
        "resident-execution-message",
        execution_id or "unknown",
        detail_id or str(nonnegative_int(detail.get("event_line"), 0)),
    )
    return {
        "output_id": output_id,
        "created_at": str(detail.get("created_at") or ""),
        "phase": phase or "commentary",
        "text": content,
        **({"questions": questions} if questions else {}),
        **({"content_parts": parts} if parts else {}),
        "execution_id": execution_id,
    }


def _messages_and_activity(
    details: list[dict[str, Any]], execution_id: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split runtime details into the messages they carry and the activity left."""

    outputs: list[dict[str, Any]] = []
    activity: list[dict[str, Any]] = []
    for detail in details:
        output = _execution_output(detail, execution_id=execution_id)
        if output is None:
            activity.append(detail)
        else:
            outputs.append(output)
    return outputs, activity


def project_events(events: Iterable[dict[str, Any]], execution_id: str = "") -> dict[str, Any]:
    """Split completed outputs from display-only details before reducing the window."""
    objects = ((nonnegative_int(event.get("sequence"), index), event)
               for index, event in enumerate(events, 1))
    details = runtime_details_from_objects(
        objects, include_updates=True, execution_id=execution_id, limit=0,
    )
    outputs, activity = _messages_and_activity(details, execution_id)
    return {
        "execution_id": execution_id,
        "outputs": outputs,
        "runtime_details": [item for item in activity if not (
            item.get("kind") in {"update", "reasoning"}
            and (item.get("status") or "running").lower() in _RUNNING_STATUSES
        )],
    }


def activity_window(previous, incoming, limit=DEFAULT_RUNTIME_DETAIL_LIMIT):
    """Keep only current cards and the latest details, including pinned running cards."""
    cards = {}
    for detail in (*previous, *incoming):
        identity = str(detail.get("id") or "")
        if identity.startswith("runtime-update:"):
            key = (identity, "")
        else:
            key = activity_identity({"type": "runtime_activity", "activity": detail,
                                     "created_at": detail.get("created_at")})
        if detail.get("kind") == "subagent":
            cards.pop(key, None)
        if key not in cards or identity.startswith("runtime-update:"):
            cards[key] = detail
    return last_runtime_details(list(cards.values()), limit)


def execution_projection_from_execution(execution_id: str, *, runtime_limit=DEFAULT_RUNTIME_DETAIL_LIMIT):
    from .scheduler.activity import read_activity
    return read_activity(execution_id, runtime_limit=runtime_limit)


class ExecutionActivityProjection:
    """Read through a single snapshot. Only retire the messages actually consumed."""

    def __init__(self, execution_id: str, *, runtime_limit=DEFAULT_RUNTIME_DETAIL_LIMIT):
        self.execution_id = execution_id
        self.runtime_limit = runtime_limit
        self.pending = []

    def read(self):
        result = execution_projection_from_execution(self.execution_id, runtime_limit=self.runtime_limit)
        self.pending = [item["output_id"] for item in result["outputs"]]
        return result

    def acknowledge(self, delivered=None):
        if delivered is not None:
            committed = {item.get("message_id") for item in delivered}
            self.pending = [key for key in self.pending if key in committed]
        if not self.pending:
            return
        from .scheduler.activity import acknowledge_outputs
        acknowledge_outputs(self.execution_id, self.pending)
        self.pending = []
