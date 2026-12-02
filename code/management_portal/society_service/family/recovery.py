"""A facade continuation recovers a particular request, never an unbound new task.

The facade owns selection and retry occurrence identity. The member mailbox owns
restoring execution input; the provider adapter owns native continuation safety.
"""
from __future__ import annotations

from typing import Any, Mapping
from datetime import datetime, timezone

from management_common.actor_identity import same_actor
from management_common.principal.principal_core import message_quote

from .message_facts import message_time
from . import relay_ledger, relay_marks, reply_lookup, roster
from .message_facts import INFO_MARKS
from ..resident import conversation_stream as resident_conversation_stream, lineage as resident_lineage
from ..state_store import get_lineage_data_store


def _instant(value):
    return message_time(value) or datetime.min.replace(tzinfo=timezone.utc)


def is_command(message: Mapping[str, Any]) -> bool:
    parts = message.get("content_parts") or []
    return bool(parts) and all(part.get("type") == "text" for part in parts) and " ".join(
        str(part.get("text") or "") for part in parts
    ).strip().rstrip("。.!！").casefold() in {"continue", "继续", "继续执行", "继续处理"}


def records(facade: Mapping[str, Any], message_ids=None) -> dict:
    return get_lineage_data_store().family_relays.get(
        facade.get("lineage_id"), facade["resident_id"], sections=["recoveries"], messages=message_ids,
    ).get("recoveries", {})


def route_restorations(facade: Mapping[str, Any], message_ids=None) -> dict:
    return get_lineage_data_store().family_relays.get(
        facade.get("lineage_id"), facade["resident_id"], sections=["route_restorations"], messages=message_ids,
    ).get("route_restorations", {})


def register(facade: Mapping[str, Any], message: Mapping[str, Any]) -> bool:
    """Register before publishing the queued input, so arrival cannot route 'continue'."""
    if not is_command(message):
        return False
    get_lineage_data_store().family_relays.register_continue(facade["lineage_id"], facade["resident_id"], message["message_id"])
    return True


def _state(repository, resident_id: str, message_id: str) -> dict:
    try:
        return repository.input_state(resident_id, message_id)
    except KeyError:
        return {"state": "missing"}


def request_status(facade: Mapping[str, Any], message_id: str) -> dict:
    return _request_statuses(facade, [message_id])[message_id]


def _request_statuses(facade, message_ids, *, status_only=False):
    from . import storage as family_storage
    from ..graph import paths as trigger_paths

    facade_id = facade["resident_id"]
    repository = resident_conversation_stream.get_repository()
    links = relay_ledger.relay_links(facade, message_ids)
    batch = relay_ledger.RelayBatch(links, via=(facade_id,))
    targets = {mid: batch.holders.get(mid, ([], (facade_id, mid))) for mid in message_ids}
    read_states = repository.input_statuses_by_id if status_only else repository.input_states_by_id
    states = read_states([pair for _, pair in targets.values()])
    result = {}
    queued = []
    for mid, (via, (owner, held)) in targets.items():
        state = states.get((owner, held), {"state": "missing"})
        if mid in links:
            state = {**state, "resident_id": owner, "member_message_id": held,
                     "title": batch.record(owner).get("title") or owner, "via": via}
        elif state["state"] == "queued":
            queued.append(mid)
        result[mid] = state
    if not queued:
        return result
    attempts = trigger_paths.latest_family_attempts(facade["lineage_id"], facade_id, queued)
    retries = repository.routing_retry_times(facade_id, queued)
    restorations = route_restorations(facade, queued)
    clocks = {mid: max([_instant(retries.get(mid)), *(_instant(item["requested_at"])
                       for item in restorations.get(mid, []))]) for mid in queued}
    for item in get_lineage_data_store().family_relays.recoveries_for(facade_id, queued).values():
        mid = item.get("request_message_id")
        if mid in clocks and item.get("route_occurrence"):
            clocks[mid] = max(clocks[mid], _instant(item.get("requested_at")))
    with get_lineage_data_store().database.read() as connection:
        routing_nodes = family_storage.routing_nodes(connection, facade["family"]["family_id"])
    for mid in queued:
        latest = attempts.get(mid, {})
        result[mid] = {"state": "routing"}
        if _instant(latest.get("occurred_at")) >= clocks[mid]:
            for failure in latest.get("failures", []):
                if failure["node_id"] in routing_nodes:
                    detail = failure["result"]
                    result[mid] = {"state": "failed", "error": detail.get("failure") or detail.get("error") or detail,
                                   "attempt_at": latest["occurred_at"]}
                    break
    return result


def can_recover(facade, request, actor):
    """The original sender or facade manager may continue the same request."""
    from ..resident import access as resident_access
    return same_actor(request.get("author_id"), actor) or resident_access.can_manage(facade, actor)


def _select(facade, message):
    repository = resident_conversation_stream.get_repository()
    facade_id = resident_lineage.resident_id(facade)
    quoted = str(message_quote(message).get("message_id") or "")
    if quoted:
        entries = records(facade, [quoted])
        quoted = str((entries.get(quoted) or {}).get("request_message_id") or quoted)
        found = repository.message(facade_id, quoted)
        if not found:
            reply = reply_lookup.relayed_reply(facade, quoted)
            quoted = str((reply or {}).get("request_message_id") or "")
            found = repository.message(facade_id, quoted) if quoted else None
        if found and found.get("role") == "user" and not records(facade, [quoted]) and can_recover(facade, found, message["author_id"]):
            return {"request_message_id": quoted}
        return {"status": "unavailable", "error": "引用的消息不是你可以恢复的 Family 请求。"}
    candidates, waiting, seen = [], [], set()
    completed = None
    # Bare continue only considers the sender's requests, never another user's work.
    selected = {}
    page = repository.read_messages(facade_id, limit=200)
    entries = records(facade, [item.get("message_id") for item in page])
    roots = {entries[mid]["request_message_id"] for item in page if (mid := item.get("message_id")) in entries
             and entries[mid].get("request_message_id")}
    if roots:
        entries.update(records(facade, roots))
    originals = repository.messages.stored_messages_many([(facade_id, mid) for mid in roots]) if roots else {}
    for item in reversed(page):
        mid = str(item.get("message_id") or "")
        if mid == message["message_id"] or item.get("role") != "user" or not same_actor(item.get("author_id"), message["author_id"]):
            continue
        historical = mid in entries
        if historical:
            mid = str(entries[mid].get("request_message_id") or "")
            item = originals.get((facade_id, mid))
            if not item or item.get("role") != "user" or not same_actor(item.get("author_id"), message["author_id"]):
                continue
        if mid in seen or mid in entries:
            continue
        seen.add(mid)
        if any(item.get(key) for key in INFO_MARKS):
            continue
        selected[mid] = (item, historical)
    statuses = _request_statuses(facade, list(selected), status_only=True)
    for mid, (item, historical) in selected.items():
        status = statuses[mid]["state"]
        if status == "failed":
            candidates.append(item)
        elif status in {"queued", "running", "routing"}:
            waiting.append(item)
        elif historical and status == "completed" and completed is None:
            completed = mid
    choices = candidates or waiting
    if len(choices) == 1:
        return {"request_message_id": choices[0]["message_id"]}
    if choices:
        return {"status": "choose", "candidates": [{"message_id": item["message_id"], "author_id": item["author_id"],
                "text": " ".join(str(p.get("text") or "") for p in item.get("content_parts") or [])[:200]} for item in choices]}
    if completed:
        return {"request_message_id": completed}
    return {"status": "unavailable", "error": "没有找到唯一可恢复的请求。请引用原请求后发送 continue。"}


def handle(facade: Mapping[str, Any], message_id: str) -> bool:
    """Repeatable after a crash. Selection is durable before any execution changes."""
    from ..resident import record_domain as resident_record_domain
    from ..domain_ports import resident_domain_port

    facade_id, lineage_id = resident_lineage.resident_id(facade), resident_lineage.lineage_id(facade)
    repository = resident_conversation_stream.get_repository()
    with resident_record_domain.state_lock(facade_id):
        entry = records(facade, [message_id]).get(message_id)
        if entry is None:
            return False
        if _state(repository, facade_id, message_id)["state"] == "cancelled":
            return True
        if entry.get("status") == "routing":
            # Finish admission if the process stopped after saving the retry intent.
            previous = _state(repository, facade_id, entry["request_message_id"])
            if previous["state"] == "cancelled":
                # Withdrawal wins over a saved retry intent, regardless of timestamps.
                entry.update(status="observing")
                with get_lineage_data_store().family_relays.transaction(lineage_id, facade_id, messages=[message_id]) as state:
                    state.setdefault("recoveries", {})[message_id] = entry
                repository.set_input_state(facade_id, message_id, "completed")
                return True
            if previous["state"] == "failed" and _instant(previous.get("updated_at")) <= _instant(entry.get("requested_at")):
                repository.reopen_input(facade_id, entry["request_message_id"])
            return True
        if entry.get("status") not in {"selecting", "selected"}:
            return True
        message = repository.message(facade_id, message_id)
        if entry["status"] == "selecting":
            entry = {"status": "selected", "requested_at": _state(repository, facade_id, message_id).get("updated_at") or message["created_at"],
                     **_select(facade, message)}
            with get_lineage_data_store().family_relays.transaction(lineage_id, facade_id, messages=[message_id]) as state:
                state.setdefault("recoveries", {})[message_id] = entry
        root = entry.get("request_message_id")
        if root:
            request = repository.message(facade_id, root)
            if not request or not can_recover(facade, request, message["author_id"]):
                entry.update(status="unavailable", error="你没有恢复这条请求的权限。")
            else:
                current = request_status(facade, root)
                try:
                    if current["state"] == "failed":
                        if current.get("resident_id"):
                            member = resident_record_domain.find_resident(current["resident_id"])
                            if not member or member.get("deleted_at"):
                                raise ValueError("原接手成员已不可用，请先安排成员。")
                            # Authorization belongs to the facade request, not arbitrary member mailbox access.
                            resident_domain_port.requeue(current["resident_id"], str(message["author_id"]), current["member_message_id"],
                                    portal_reason="Family sender resumes the original relayed request")
                            entry.update(status="observing", resumed=True)
                        else:
                            # This input is the new occurrence; payload remains the original request.
                            entry.update(status="routing", route_occurrence=message_id, resumed=True)
                            with get_lineage_data_store().family_relays.transaction(lineage_id, facade_id, messages=[message_id]) as state:
                                state.setdefault("recoveries", {})[message_id] = entry
                            if _state(repository, facade_id, root)["state"] == "failed":
                                repository.reopen_input(facade_id, root)
                    else:
                        entry.update(status="observing")
                except (KeyError, ValueError, PermissionError, RuntimeError) as exc:
                    # A concurrent automatic recovery may have won. Observe it, never duplicate it.
                    if request_status(facade, root)["state"] in {"queued", "running"} and current.get("resident_id"):
                        entry.update(status="observing")
                    else:
                        entry.update(status="failed", error=str(exc))
        with get_lineage_data_store().family_relays.transaction(lineage_id, facade_id, messages=[message_id]) as state:
            state.setdefault("recoveries", {})[message_id] = entry
        if entry.get("status") != "routing":
            repository.set_input_state(facade_id, message_id, "completed")
        return True


def arrival(facade, message_id: str) -> str | None:
    """Translate a recovery occurrence into its original routing payload, or suppress it."""
    entries = records(facade, [message_id])
    if message_id in entries:
        handle(facade, message_id)
        entry = records(facade, [message_id])[message_id]
        entries = get_lineage_data_store().family_relays.recoveries_for(facade["resident_id"], [entry.get("request_message_id")])
        if _state(resident_conversation_stream.get_repository(), resident_lineage.resident_id(facade), message_id)["state"] != "queued":
            return None
        related = [item for item in entries.values() if item.get("route_occurrence")
                   and item.get("request_message_id") == entry.get("request_message_id")]
        latest = max(related, key=lambda item: _instant(item.get("requested_at")), default={})
        return str(entry["request_message_id"]) if latest.get("route_occurrence") == message_id else None
    # The recovery occurrence owns the retry; the reopened original must not also trigger it.
    if message_id in route_restorations(facade, [message_id]):
        return None  # Explicit recovery already owns direct delivery to its verified target.
    entries = get_lineage_data_store().family_relays.recoveries_for(facade["resident_id"], [message_id])
    if any(item.get("request_message_id") == message_id and item.get("route_occurrence") for item in entries.values()):
        return None
    return message_id


def relay_completed(facade, request_id):
    repository = resident_conversation_stream.get_repository()
    owner = resident_lineage.resident_id(facade)
    entries = get_lineage_data_store().family_relays.recoveries_for(owner, [request_id])
    occurrences = [(owner, mid) for mid, entry in entries.items()
                   if entry.get("request_message_id") == request_id and entry.get("route_occurrence")]
    for key, state in repository.input_statuses_by_id(occurrences).items():
        if state["state"] == "queued":
            repository.set_input_state(*key, "completed")


def reconcile_failed_route_tasks() -> None:
    """Repair lost failure notifications from durable task and input receipts."""
    from .task_receipts import RECEIPTS

    with get_lineage_data_store().database.read() as connection:
        rows = connection.execute(f"""SELECT DISTINCT child.resident_id, child.message_id
            FROM ({RECEIPTS}) task
            JOIN conversation_input_states child
              ON child.resident_id=task.target_id
             AND child.message_id=task.message_id AND child.state='failed'
            JOIN conversation_input_states parent
              ON parent.resident_id=task.facade_id
             AND parent.message_id=task.source_message_id
             AND parent.state='queued'
            WHERE task.trigger='route'""").fetchall()
    for row in rows:
        route_task_failed(row["resident_id"], row["message_id"])


def route_task_failed(resident_id: str, message_id: str) -> None:
    """Project an admitted Router input's failure without requiring a Trigger Path."""
    from . import task_receipts as family_task_receipts; from ..resident import record_domain as resident_record_domain; from ..graph import paths as trigger_paths

    router = resident_record_domain.find_resident(resident_id)
    if not router:
        return
    repository = resident_conversation_stream.get_repository()
    state = _state(repository, resident_id, message_id)
    if state["state"] != "failed":
        return
    original = repository.message(resident_id, message_id) or {}
    ref = repository.message_business_ref(resident_id, message_id)
    source = relay_marks.parse_relay_mark(ref.removeprefix("family-route/")) if ref.startswith("family-route/") else None
    family = router.get("family") or {}
    if not source or family.get("role") != "router" or original.get("author_id") != source[0]:
        return
    facade = resident_record_domain.find_resident(source[0])
    if not facade or (facade.get("family") or {}).get("family_id") != family.get("family_id"):
        return
    lineage_id = router["lineage_id"]
    handoff = trigger_paths.resident_input(lineage_id, resident_id, message_id) or {}
    event = handoff.get("event") or {}
    payload = event.get("payload") or {}
    witnessed = (event.get("type") == "resident.message_received"
                 and (payload.get("resident_id"), payload.get("message_id")) == source)
    if not witnessed and family_task_receipts.route_source(lineage_id, resident_id, message_id) != source:
        return
    routing_failed({"occurred_at": original.get("created_at"), "payload": {
        "resident_id": source[0], "message_id": source[1],
    }}, str((state.get("error") or {}).get("message") or "Family Router 执行失败"))


def routing_failed(event, error: str, *, node_id: str = ""):
    """Close a failed routing attempt so the facade shows it and can explicitly retry."""
    from ..resident import record_domain as resident_record_domain
    payload = event.get("payload") or {}
    facade_id, request_id = str(payload.get("resident_id") or ""), str(payload.get("message_id") or "")
    ref = str(payload.get("input_business_ref") or "")
    if ref.startswith("family-route/"):
        parsed = relay_marks.parse_relay_mark(ref.removeprefix("family-route/"))
        if parsed:
            facade_id, request_id = parsed
    facade = resident_record_domain.find_resident(facade_id) if facade_id else None
    if not roster.is_facade(facade) or not request_id or request_id in relay_ledger.relay_links(facade, [request_id]):
        return
    if node_id:
        from . import storage as family_storage
        with get_lineage_data_store().database.read() as connection:
            if node_id not in family_storage.routing_nodes(connection, facade["family"]["family_id"]):
                return
    with resident_record_domain.state_lock(facade_id):
        entries = get_lineage_data_store().family_relays.recoveries_for(facade_id, [request_id])
        related = [(mid, item) for mid, item in entries.items() if item.get("request_message_id") == request_id and item.get("route_occurrence")]
        if any(_instant(item["requested_at"]) > _instant(event.get("occurred_at"))
               for item in route_restorations(facade, [request_id]).get(request_id) or []):
            return
        if related and max(_instant(item.get("requested_at")) for _, item in related) > _instant(event.get("occurred_at")):
            return  # An earlier attempt cannot fail a newer retry.
        repository = resident_conversation_stream.get_repository()
        if request_id in relay_ledger.relay_links(facade, [request_id]) or _state(repository, facade_id, request_id)["state"] != "queued":
            return
        if _instant(repository.routing_retry_at(facade_id, request_id)) > _instant(event.get("occurred_at")):
            return
        repository.set_input_state(facade_id, request_id, "failed", error={"message": error})
        states = repository.input_statuses_by_id([(facade_id, mid) for mid, _ in related])
        for key, state in states.items():
            if state["state"] == "queued":
                repository.set_input_state(*key, "failed", error={"message": error})


def view(facade, entry):
    """Project recovery progress with the same member objects as ordinary relays."""
    result = {"state": "recovery", **entry, "original_message_id": entry.get("request_message_id") or ""}
    if entry.get("request_message_id") and entry.get("status") in {"routing", "observing"}:
        current = request_status(facade, entry["request_message_id"])
        result.update({key: value for key, value in current.items() if key != "state"})
        result["status"] = current["state"]
    if "via" in result:
        result["via"] = [
            {"resident_id": resident_id, **roster.member_view(resident_id)}
            for resident_id in result["via"]
        ]
    return result
