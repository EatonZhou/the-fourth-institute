"""The stored Program runtime of a Lineage: its shape, the normalization rule every stored
object passes on write, transactions and reads, the
participants' state maps and the runtime clock.

The work on it lives with what it is about: occurrences (``lineage_program_occurrences``),
time sources (``lineage_program_schedules``), queued wire deliveries
(``lineage_program_wire_queue``), observation baselines (``lineage_program_observations``),
Effect results (``lineage_program_effect_results``) and Resident inputs
(``lineage_program_resident_inputs``).
"""

from __future__ import annotations
from management_common.clock import utc_now

import re
from ..resident.input_constraints import fresh_text_constraints
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime
from typing import Any, Iterable, Iterator

from management_common.clock import utc_now_iso
from . import primitives as lineage_primitives; from .. import program_work_storage
from ..state_store import get_lineage_data_store


RUNTIME_SCHEMA = "tfi.hatg-program-runtime"
MAX_EVENT_CURSORS = 256
MAX_EVENT_FIRE_CURSORS = 256
# An Event Source watching several Residents keeps one observation per Resident.
MAX_WATCHED_RESIDENTS = 200


def _normalize_pending_delivery(raw: dict[str, Any]) -> dict[str, Any]:
    item = deepcopy(raw)
    prompt = item.pop("prompt", None)
    packet = item.pop("packet", None)
    arguments = item.pop("arguments", None)
    # A packet owns its content budgets, including text inside carried facts.
    # Delivery metadata must not impose a second, smaller budget on that content.
    result = lineage_primitives.normalize_argument_object(item)
    if "arguments" in raw:
        result["arguments"] = lineage_primitives.normalize_invocation_arguments(arguments)
    if "prompt" in raw:
        result["prompt"] = lineage_primitives.normalize_invocation_prompt(prompt)
    if packet:
        fields = {"schema", "key", "message", "events", "priority", "parent_packet_ids"}
        content = lineage_primitives.normalize_packet({key: value for key, value in packet.items() if key in fields})
        metadata = lineage_primitives.normalize_argument_object({key: value for key, value in packet.items() if key not in fields})
        result["packet"] = {**metadata, **content.to_dict()}
    return result


def empty_runtime() -> dict[str, Any]:
    return {
        "schema": RUNTIME_SCHEMA,
        "event_sources": {},
        "event_wires": {},
        # Expired deliveries waiting for their expiry notice; each is
        # recorded when it expires.
        "expired_deliveries": [],
        # Invocations whose input has not settled. Every invocation and its
        # outcome is recorded in trigger_paths.
        # Runtime checkpoints for executable graph components share one
        # persistence collection.
        "component_states": {},
        # How the Resident runs each Event delivery: in a fresh context,
        # and for a task that only runs one command, without a model.  Keyed
        # by the delivered message id; written before the delivery.
        "delivery_profiles": {},
    }


_CONTROL_CHARACTER = re.compile(r"[\x00-\x1f]")


def _item_id(value: object, *, field: str) -> str:
    # Every runtime read checks each stored ID (cursors included), so this stays in C.
    item_id = str(value or "").strip()
    if (
        not item_id
        or len(item_id) > 240
        or _CONTROL_CHARACTER.search(item_id)
    ):
        raise ValueError(f"{field} is invalid")
    return item_id


def _lenient_count(value: object) -> int:
    """A stored counter; anything that is not a number counts as 0."""

    try:
        number = int(value or 0)
    except (TypeError, ValueError):
        number = 0
    return max(0, number)


def _optional_id(value: object, *, field: str) -> str:
    """A stored ID that may be absent: "" stays "", anything else must be valid."""

    text = str(value or "").strip()
    return _item_id(text, field=field) if text else ""


def _unique_ids(values: object, *, field: str) -> list[str]:
    result: list[str] = []
    for raw in values or []:
        item_id = _item_id(raw, field=field)
        if item_id not in result:
            result.append(item_id)
    return result


def _normalized_observation(source: dict[str, Any]) -> dict[str, Any]:
    """The live observation one Event Source (or one watched Resident of it) keeps."""

    result: dict[str, Any] = {}
    state_locator = str(source.get("state_locator") or "").strip()
    state_signature = str(source.get("state_signature") or "").strip()
    state_value = str(source.get("state_value") or "").strip()
    if state_locator and state_signature and state_value:
        result["state_locator"] = _item_id(state_locator, field="state locator")
        result["state_signature"] = _item_id(state_signature, field="state signature")
        result["state_value"] = _item_id(state_value, field="state value")
        result["state_generation"] = _lenient_count(source.get("state_generation"))
        if source.get("state_epoch"):
            result["state_epoch"] = _item_id(source["state_epoch"], field="observation epoch")
    completion_locator = str(source.get("completion_locator") or "").strip()
    if completion_locator:
        result["completion_locator"] = _item_id(completion_locator, field="Resident completion locator")
        result["completion_message_id"] = _optional_id(
            source.get("completion_message_id"), field="Resident completion message id",
        )
        completion_at = _optional_id(source.get("completion_at"), field="Resident completion timestamp")
        if completion_at:
            result["completion_at"] = completion_at
        result["completion_generation"] = _lenient_count(source.get("completion_generation"))
    return result


def _fire_budget_state(source: dict[str, Any]) -> dict[str, Any]:
    """Fired cursors and counters, kept once the source has fired or was reset."""

    if not any(
        key in source
        for key in ("fired_cursors", "fire_count", "fire_generation", "last_fired_at")
    ):
        return {}
    result: dict[str, Any] = {
        "fired_cursors": _unique_ids(source.get("fired_cursors"), field="Event fire cursor")[
            -MAX_EVENT_FIRE_CURSORS:
        ],
        "fire_count": _lenient_count(source.get("fire_count")),
        "fire_generation": _lenient_count(source.get("fire_generation")),
    }
    last_fired_at = _optional_id(source.get("last_fired_at"), field="Event last_fired_at")
    if last_fired_at:
        result["last_fired_at"] = last_fired_at
    return result


def _last_delivery_state(last_delivery: dict[str, Any]) -> dict[str, Any]:
    """Counts of the source's latest fan-out, by delivery status."""

    statuses = last_delivery.get("statuses")
    normalized_statuses: dict[str, int] = {}
    if isinstance(statuses, dict):
        for raw_status, raw_count in list(statuses.items())[:24]:
            status = _item_id(raw_status, field="delivery status")
            count = _lenient_count(raw_count)
            if count:
                normalized_statuses[status] = count
    result: dict[str, Any] = {
        "at": str(last_delivery.get("at") or ""),
        "total_count": max(0, int(last_delivery.get("total_count") or 0)),
        "delivered_count": max(0, int(last_delivery.get("delivered_count") or 0)),
        "queued_count": max(0, int(last_delivery.get("queued_count") or 0)),
        "dropped_count": max(0, int(last_delivery.get("dropped_count") or 0)),
        "failed_count": max(0, int(last_delivery.get("failed_count") or 0)),
        "statuses": normalized_statuses,
    }
    # Older snapshots counted a filtered route as a delivery. Bound the
    # projection by the remaining outcomes without changing stored history.
    if normalized_statuses.get("empty") and "total_count" in last_delivery:
        possible = (result["total_count"] - normalized_statuses["empty"]
                    - result["queued_count"] - result["dropped_count"] - result["failed_count"])
        result["delivered_count"] = min(result["delivered_count"], max(0, possible))
    for identity_field in ("event_id", "trigger_path_id"):
        identity = _optional_id(last_delivery.get(identity_field), field=f"Event delivery {identity_field}")
        if identity:
            result[identity_field] = identity
    return result


def _file_observation(source: dict[str, Any]) -> dict[str, Any]:
    file_locator = str(source.get("file_locator") or "").strip()
    file_signature = str(source.get("file_signature") or "").strip()
    if not (file_locator and file_signature):
        return {}
    return {
        "file_locator": _item_id(file_locator, field="file locator"),
        "file_signature": _item_id(file_signature, field="file signature"),
        "file_generation": _lenient_count(source.get("file_generation")),
    }


def _watched_subject_observations(source: dict[str, Any]) -> dict[str, Any]:
    """One observation per watched Resident of a source that watches several."""

    subjects = source.get("subjects")
    if not isinstance(subjects, dict):
        return {}
    normalized_subjects: dict[str, dict[str, Any]] = {}
    for raw_subject, raw_state in list(subjects.items())[:MAX_WATCHED_RESIDENTS]:
        subject = _item_id(raw_subject, field="watched Resident")
        state = raw_state if isinstance(raw_state, dict) else {}
        normalized_state = _normalized_observation(state)
        if state.get("rebaseline"):
            normalized_state["rebaseline"] = True
        if normalized_state:
            normalized_subjects[subject] = normalized_state
    return {"subjects": normalized_subjects} if normalized_subjects else {}


def _countdown_timer(source: dict[str, Any]) -> dict[str, Any]:
    timer_due_at = str(source.get("timer_due_at") or "").strip()
    timer_started_at = str(source.get("timer_started_at") or "").strip()
    if not (timer_due_at and timer_started_at):
        return {}
    return {
        "timer_due_at": _item_id(timer_due_at, field="timer due_at"),
        "timer_started_at": _item_id(timer_started_at, field="timer started_at"),
        "timer_delay_seconds": max(1, int(source.get("timer_delay_seconds") or 1)),
        "timer_generation": max(0, int(source.get("timer_generation") or 0)),
    }


def _recurring_schedule_state(source: dict[str, Any]) -> dict[str, Any]:
    """The next occurrence of a recurring source and the one being committed."""

    recurring_contract = str(source.get("recurring_contract") or "").strip()
    next_scheduled_at = str(source.get("next_scheduled_at") or "").strip()
    if not (recurring_contract and next_scheduled_at):
        return {}
    result: dict[str, Any] = {
        "recurring_contract": _item_id(recurring_contract, field="recurring schedule contract"),
        "next_scheduled_at": _item_id(next_scheduled_at, field="next scheduled_at"),
        "next_due_at": _item_id(source.get("next_due_at"), field="next due_at"),
    }
    next_missed_count = max(0, int(source.get("next_missed_count") or 0))
    if next_missed_count:
        result["next_missed_count"] = next_missed_count
    result["generation"] = max(0, int(source.get("generation") or 0))
    last_scheduled_at = _optional_id(source.get("last_scheduled_at"), field="last scheduled_at")
    if last_scheduled_at:
        result["last_scheduled_at"] = last_scheduled_at
    pending_scheduled_at = _optional_id(source.get("pending_scheduled_at"), field="pending scheduled_at")
    if pending_scheduled_at:
        result.update({
            "pending_scheduled_at": pending_scheduled_at,
            "pending_next_scheduled_at": _item_id(
                source.get("pending_next_scheduled_at"), field="pending next scheduled_at",
            ),
            "pending_due_at": _item_id(source.get("pending_due_at"), field="pending due_at"),
            "pending_next_due_at": _item_id(source.get("pending_next_due_at"), field="pending next due_at"),
            "pending_observed_at": _item_id(source.get("pending_observed_at"), field="pending observed_at"),
            "pending_missed_count": max(0, int(source.get("pending_missed_count") or 0)),
            "pending_generation": max(0, int(source.get("pending_generation") or 0)),
        })
    return result


def _normalized_event_source(source: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {
        "consumed_cursors": _unique_ids(source.get("consumed_cursors"), field="event cursor")[
            -MAX_EVENT_CURSORS:
        ],
    }
    if source.get("paused"):
        result["paused"] = True
        result["paused_at"] = str(source.get("paused_at") or "")
    if source.get("rebaseline"):
        result["rebaseline"] = True
    result.update(_fire_budget_state(source))
    if "fanout_settled_generation" in source:
        result["fanout_settled_generation"] = int(source["fanout_settled_generation"])
    if isinstance(source.get("last_delivery"), dict):
        result["last_delivery"] = _last_delivery_state(source["last_delivery"])
    result.update(_file_observation(source))
    result.update(_normalized_observation(source))
    result.update(_watched_subject_observations(source))
    result.update(_countdown_timer(source))
    result.update(_recurring_schedule_state(source))
    return result


def _dispatch_fields(raw: dict[str, Any]) -> dict[str, str]:
    token = _optional_id(raw.get("dispatch_token"), field="pending event dispatch token")
    if not token:
        return {}
    return {"dispatch_token": token, "dispatch_started_at": str(raw.get("dispatch_started_at") or "").strip()}


def _normalized_pending_event(wire_id: str, raw_pending: object) -> dict[str, Any]:
    """One Event waiting on a wire; one held for manual recovery is kept as it is."""

    if not isinstance(raw_pending, dict):
        raise ValueError("pending Event wire item must be a dict")
    if raw_pending.get("recovery_blocked"):
        return deepcopy(raw_pending)
    event = deepcopy(raw_pending.get("event")) if isinstance(raw_pending.get("event"), dict) else {}
    event_id = _item_id(event.get("id"), field="pending event id")
    event_type = _item_id(event.get("type"), field="pending event type")
    event["id"] = event_id
    event["type"] = event_type
    pending: dict[str, Any] = {
        "event_source_id": _item_id(raw_pending.get("event_source_id"), field="pending event source id"),
        "cursor": _item_id(raw_pending.get("cursor"), field="pending event cursor"),
        "subscriber_id": _item_id(
            raw_pending.get("subscriber_id") or wire_id, field="pending event subscriber",
        ),
        "claim_token": _item_id(raw_pending.get("claim_token"), field="pending event claim token"),
        "event": event,
        "queued_at": _item_id(raw_pending.get("queued_at"), field="pending event queued_at"),
        "expires_at": str(raw_pending.get("expires_at") or "").strip(),
    }
    if isinstance(raw_pending.get("invocation"), dict):
        pending["invocation"] = _normalize_pending_delivery(raw_pending["invocation"])
    pending["revision"] = max(0, int(raw_pending.get("revision") or 0))
    if "prompt_override" in raw_pending:
        pending["prompt_override"] = lineage_primitives.normalize_invocation_prompt(raw_pending["prompt_override"])
    pending.update(_dispatch_fields(raw_pending))
    pending["attempt_count"] = max(0, int(raw_pending.get("attempt_count") or 0))
    last_attempt_at = _optional_id(
        raw_pending.get("last_attempt_at"), field="pending event last attempt timestamp",
    )
    if last_attempt_at:
        pending["last_attempt_at"] = last_attempt_at
    last_error = str(raw_pending.get("last_error") or "").strip()
    if last_error:
        pending["last_error"] = last_error[:1000]
    retry_at = _optional_id(raw_pending.get("retry_at"), field="pending event retry timestamp")
    if retry_at:
        pending["retry_at"] = retry_at
    return pending


def _normalized_expired_delivery(raw_expired: dict[str, Any]) -> dict[str, Any]:
    if raw_expired.get("recovery_blocked"):
        return deepcopy(raw_expired)
    event = deepcopy(raw_expired.get("event")) if isinstance(raw_expired.get("event"), dict) else {}
    return {
        "event_source_id": _item_id(raw_expired.get("event_source_id"), field="expired event source id"),
        "wire_id": _item_id(raw_expired.get("wire_id"), field="expired event wire id"),
        "cursor": _item_id(raw_expired.get("cursor"), field="expired event cursor"),
        "event": event,
        "expired_at": _item_id(raw_expired.get("expired_at"), field="expired event timestamp"),
        **_dispatch_fields(raw_expired),
    }


def _mapping(item: dict[str, Any], field: str) -> dict[str, Any]:
    value = item.get(field)
    return value if isinstance(value, dict) else {}


def _normalize(raw: object) -> dict[str, Any]:
    item = raw if isinstance(raw, dict) else {}
    result = empty_runtime()
    for raw_source_id, raw_source in _mapping(item, "event_sources").items():
        source_id = _item_id(raw_source_id, field="event_source_id")
        result["event_sources"][source_id] = _normalized_event_source(
            raw_source if isinstance(raw_source, dict) else {}
        )
    for raw_wire_id, raw_wire in _mapping(item, "event_wires").items():
        wire_id = _item_id(raw_wire_id, field="event wire id")
        wire = raw_wire if isinstance(raw_wire, dict) else {}
        pending_events = [
            _normalized_pending_event(wire_id, raw_pending)
            for raw_pending in wire.get("pending_events") or []
        ]
        if pending_events:
            result["event_wires"][wire_id] = {"pending_events": pending_events}
    result["expired_deliveries"] = [
        _normalized_expired_delivery(raw_expired)
        for raw_expired in item.get("expired_deliveries") or []
        if isinstance(raw_expired, dict)
    ]
    result["component_states"] = {
        _item_id(component_id, field="Program component id"): deepcopy(state)
        for component_id, state in _mapping(item, "component_states").items()
        if isinstance(state, dict)
    }
    result["delivery_profiles"] = {
        _item_id(message_id, field="delivery message id"): _delivery_profile(profile)
        for message_id, profile in _mapping(item, "delivery_profiles").items()
        if isinstance(profile, dict)
    }
    return result


def _delivery_profile(raw: dict[str, Any]) -> dict[str, Any]:

    result = {"isolated": bool(raw.get("isolated"))}
    if raw.get('execution_constraints') is not None:
        constraints = raw['execution_constraints']
        if not result['isolated'] or not fresh_text_constraints(constraints):
            raise ValueError('Invalid constrained delivery profile')
        result['execution_constraints'] = dict(constraints)
    return result


def _normalize_object(field: str, key: str, value: Any) -> Any:
    """Normalize one stored object exactly as it would be within the whole runtime."""

    if field == "expired_deliveries":
        return _normalize({field: value})[field]
    return next(iter(_normalize({field: {key: value}})[field].values()), None)


@contextmanager
def _runtime_transaction(lineage_id: str) -> Iterator[program_work_storage.ProgramWork]:
    """Mutate the objects the caller touches; each is locked only by its own users."""

    clean_id = _item_id(lineage_id, field="lineage_id")
    with program_work_storage.transaction(
        get_lineage_data_store().database, clean_id, normalize=_normalize_object,
    ) as runtime:
        yield runtime
    if runtime.changed:
        from ..changes import lineage_changed

        lineage_changed(clean_id, runtime=True)


def _iso_now() -> str:
    return utc_now_iso(clock=datetime)


def _utc_now() -> datetime:
    """The runtime clock: every Program runtime module reads the time here."""

    return utc_now(clock=datetime)


def read_runtime(lineage_id: str) -> dict[str, Any]:
    clean_id = _item_id(lineage_id, field="lineage_id")
    with get_lineage_data_store().database.read_current() as connection:
        stored = program_work_storage.read(connection, clean_id)
        return {**empty_runtime(), **stored}


def _selected(lineage_id: str, field: str, keys: Iterable[str] | None) -> dict[str, Any]:
    clean_id = _item_id(lineage_id, field="lineage_id")
    wanted = None if keys is None else [_item_id(key, field=field) for key in keys]
    if wanted == []:
        return {}
    with get_lineage_data_store().database.read_current() as connection:
        return program_work_storage.read(connection, clean_id, collection=field, keys=wanted).get(field, {})


def read_event_sources(lineage_id: str, keys: Iterable[str]) -> dict[str, Any]:
    return _selected(lineage_id, "event_sources", keys)


def read_event_wires(lineage_id: str, keys: Iterable[str] | None = None) -> dict[str, Any]:
    return _selected(lineage_id, "event_wires", keys)


def _read_object(lineage_id: str, field: str, key: str) -> Any:
    """One stored source, operator or delivery profile, read on its own."""

    clean_id = _item_id(lineage_id, field="lineage_id")
    with get_lineage_data_store().database.read_current() as connection:
        return program_work_storage.read_object(connection, clean_id, field, key)


def traversal_counts(lineage_id: str, groups: set[str]) -> dict[str, int]:
    with get_lineage_data_store().database.read_current() as connection:
        rows = connection.execute(
            "SELECT key AS operator_id,payload->'traversal_count' AS count FROM lineage_program_work "
            "WHERE lineage_id=%s AND collection='component_states' AND key=ANY(%s) AND payload ? 'traversal_count'",
            (lineage_id, sorted(groups)),
        ).fetchall()
    return {row["operator_id"]: row["count"] for row in rows}


def read_component_state(lineage_id: str, component_id: str) -> dict[str, Any]:
    """Read one executable component's state from the Program-owned runtime."""

    clean_id = _item_id(component_id, field="Program component id")
    return _read_object(lineage_id, "component_states", clean_id) or {}


@contextmanager
def component_state_transaction(
    lineage_id: str,
    component_id: str,
) -> Iterator[dict[str, Any]]:
    """Atomically mutate one executable component's runtime checkpoint."""

    clean_id = _item_id(component_id, field="Program component id")
    with _runtime_transaction(lineage_id) as runtime:
        state = runtime["component_states"].setdefault(clean_id, {})
        yield state
        if not state:
            runtime["component_states"].pop(clean_id, None)


def migrate_objects(source_id: str, target_id: str, object_ids: set[str], *, dropped_wire_ids: set[str]) -> None:
    """Move cursors, budgets, latest results and queued work with moved objects.

    Moved objects need not be idle: an Event Source keeps its cursor and
    budget, an Effect its latest result, an operator its state, and an internal
    wire its queued deliveries, so consumed facts are never replayed. Queued
    deliveries on detached wires are deleted with the wire. Resident
    invocations and Run history stay in the originating Lineage. Caller holds
    both execution authorities and the shared state transaction.
    """
    with _runtime_transaction(source_id) as source, _runtime_transaction(target_id) as target:
        from ..graph import delivery_budget as wire_delivery_budget
        wire_delivery_budget.forget(source_id, dropped_wire_ids)
        wire_delivery_budget.move(source_id, target_id, object_ids)
        for wire_id in dropped_wire_ids:
            source["event_wires"].pop(wire_id, None)
        for field in ("event_sources", "event_wires", "component_states"):
            for object_id in object_ids & source[field].keys():
                if object_id in target[field]:
                    raise ValueError("目标 Lineage 已存在相同 ID 的运行状态：" + object_id)
                target[field][object_id] = source[field].pop(object_id)


def record_latest_effect(lineage_id, effect_id, step_id, status, finished_at):
    from management_common.database.time import instant, iso_time
    at = instant(finished_at)
    with component_state_transaction(lineage_id, effect_id) as state:
        previous = state.get("latest_effect") or {}
        if not previous or (at, step_id) >= (instant(previous["finished_at"]), previous["step_id"]):
            state["latest_effect"] = {
                "finished_at": iso_time(at), "step_id": step_id,
                "status": {"succeeded": "completed", "timed_out": "failed"}.get(status, status),
            }
