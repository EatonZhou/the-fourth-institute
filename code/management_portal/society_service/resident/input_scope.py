"""An authenticated business caller's grant for one isolated Resident input.

Grants contain input ownership and integrity, never execution configuration or state.
Message, Input, Queue and Event remain owned by Resident Conversation.
"""
from __future__ import annotations

import json

import copy
from management_common.json_columns import json_text
from management_common.location_records import located_record
from management_portal.permission_system.access.portal_access_control import get_portal_access_store
from ..state_store import get_lineage_data_store


def _database():
    return get_lineage_data_store().database


def register(*, resident_id: str, message_id: str, actor: str, profile: dict) -> None:
    """Called by the business domain after checking its published Invoke grant."""
    descriptor = json_text(profile, sort_keys=True, ensure_ascii=False)
    def commit(connection):
        row = connection.execute('SELECT actor,descriptor FROM input_scopes WHERE resident_id=%s AND message_id=%s',
                                 (resident_id, message_id)).fetchone()
        if row and (row["actor"] != actor or located_record(row["descriptor"]) != located_record(json.loads(descriptor))):
            raise ValueError("Resident input scope is immutable")
        connection.execute('INSERT INTO input_scopes VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING',
                           (resident_id, message_id, actor, descriptor))
    _database().write(commit)


def get(resident_id: str, message_id: str) -> dict:
    with _database().read() as connection:
        row = connection.execute('SELECT actor,descriptor FROM input_scopes WHERE resident_id=%s AND message_id=%s',
                                 (resident_id, message_id)).fetchone()
    return {"actor": row["actor"], "profile": located_record(row["descriptor"])} if row else {}


def scoped_ids(resident_id: str, message_ids: list[str]) -> set[str]:
    with _database().read() as connection:
        rows = connection.execute(
            "SELECT message_id FROM input_scopes WHERE resident_id = %s AND message_id = ANY(%s)",
            (resident_id, message_ids),
        )
        return {row["message_id"] for row in rows.fetchall()}


def contains_any(resident_id: str, message_ids: list[str]) -> bool:
    """Whether any selected message belongs to an isolated input."""
    with _database().read() as connection:
        return connection.execute(
            "SELECT 1 FROM input_scopes WHERE resident_id = %s AND message_id = ANY(%s) LIMIT 1",
            (resident_id, message_ids),
        ).fetchone() is not None


def permits(resident_id: str, actor: str, message_id: str) -> bool:
    return permitted(get(resident_id, message_id), actor, resident_id)


def permitted(scope: dict, actor: str, resident_id: str) -> bool:
    if not scope:
        return False
    from . import access, record_domain
    if scope["actor"] == actor and get_portal_access_store().is_active(actor):
        return True
    if not access.resident_visible_to_actor(record_domain.find_resident(resident_id), actor):
        raise PermissionError("无权查看此 Resident 输入")
    return True


def permits_message(repository, resident_id: str, actor: str, message_id: str, *, message: dict | None = None) -> bool:
    if message is None:
        message = repository.message(resident_id, message_id) or {}
    input_id = message_id if message.get("role") == "user" else message.get("reply_to_message_id", "")
    return bool(input_id) and permits(resident_id, actor, input_id)


def select_snapshot(snapshot: dict, message_id: str, repository, resident_id: str, *, history_limit: int = 200) -> dict:
    from .conversation_records import DEFAULT_HISTORY_LIMIT, MAX_HISTORY_LIMIT

    # Do not copy unrelated history or queue entries only to discard them.
    value = copy.deepcopy({key: item for key, item in snapshot.items()
                           if key not in {"messages", "input_states", "activities", "queue"}})
    queue = snapshot["queue"]
    value["queue"] = copy.deepcopy({**queue, "items": [
        item for item in queue.get("items", []) if item.get("message_id") == message_id
    ]})
    state = repository.input_state(resident_id, message_id)
    final_ids = state.get("reply_message_ids", [])
    # Input state records terminal replies only. Query the durable reply relation
    # so intermediate replies and cards recorded after the final answer are visible.
    replies = repository.replies(
        resident_id, message_id,
        limit=max(1, min(int(history_limit or DEFAULT_HISTORY_LIMIT), MAX_HISTORY_LIMIT)),
    )
    seen = {item["message_id"] for item in replies}
    missing = [mid for mid in final_ids if mid not in seen]
    selected = repository.selected_messages(resident_id, [message_id, *missing])
    replies.extend(selected[mid] for mid in missing)
    value["messages"] = [selected[message_id], *replies]
    value["input_states"] = [state]
    value["activities"] = []
    if value["state"].get("active_message_id") != message_id:
        value["state"]["active_message_id"] = ""
    value["next_page_token"] = ""
    return value


def select_events(result: dict, message_id: str) -> dict:
    # Preserve cursor envelopes so a filtered caller can still detect transport gaps.
    result = copy.deepcopy(result)
    for event in result.get("events", []):
        payload = event.get("payload") or {}
        item = payload.get("input_state") or payload.get("message") or {}
        if item.get("message_id") != message_id and item.get("reply_to_message_id") != message_id:
            event.pop("payload", None)
            event["payload_omitted"] = True
    return result
