"""A facade continuation recovers a particular request, never an unbound new task.

The facade owns selection and retry occurrence identity. The member mailbox owns
restoring execution input; the provider adapter owns native continuation safety.
"""
from __future__ import annotations

from typing import Any, Mapping
from contextlib import ExitStack
from datetime import datetime, timezone
from itertools import islice

from management_common.actor_identity import same_actor
from management_common.principal.principal_core import message_quote

from .message_facts import message_time
from . import relay_ledger, relay_marks, reply_lookup, roster
from .message_facts import INFO_MARKS
from ..resident import conversation_stream as resident_conversation_stream, lineage as resident_lineage
from .. import invariant_locks
from ..domain_ports import relay_reconciliation_port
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
    from .task_receipts import route_progress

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
    attempts = route_progress(facade["lineage_id"], facade_id, queued)
    retries = repository.routing_retry_times(facade_id, queued)
    restorations = route_restorations(facade, queued)
    clocks = {mid: max([_instant(retries.get(mid)), *(_instant(item["requested_at"])
                       for item in restorations.get(mid, []))]) for mid in queued}
    for item in get_lineage_data_store().family_relays.recoveries_for(facade_id, queued).values():
        mid = item.get("request_message_id")
        if mid in clocks and item.get("route_occurrence"):
            clocks[mid] = max(clocks[mid], _instant(item.get("requested_at")))
    for mid in queued:
        failure = attempts.get(mid)
        result[mid] = (failure if failure and _instant(failure["attempt_at"]) >= clocks[mid]
                       else {"state": "routing"})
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
    # Keep the existing recovery horizon. Most commands only need identities.
    page = [item for item in islice(repository.history.recent_headers(facade_id), 200)
            if item.get("message_id") != message["message_id"] and item.get("role") == "user"
            and same_actor(item.get("author_id"), message["author_id"])]
    entries = records(facade, [item.get("message_id") for item in page])
    roots = {entries[mid]["request_message_id"] for item in page if (mid := item.get("message_id")) in entries
             and entries[mid].get("request_message_id")}
    if roots:
        entries.update(records(facade, roots))
    originals = repository.messages.stored_messages_many([(facade_id, mid) for mid in roots]) if roots else {}
    for item in page:
        mid = str(item.get("message_id") or "")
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
        bodies = {mid: item for (_, mid), item in originals.items()}
        bodies.update(repository.selected_messages(facade_id, [
            item["message_id"] for item in choices if item["message_id"] not in bodies
        ]))
        return {"status": "choose", "candidates": [
            {"message_id": item["message_id"], "author_id": item["author_id"],
             "text": " ".join(str(p.get("text") or "") for p in item.get("content_parts") or [])[:200]}
            for choice in choices if (item := bodies.get(choice["message_id"]))
            and same_actor(item.get("author_id"), message["author_id"])
        ]}
    if completed:
        return {"request_message_id": completed}
    return {"status": "unavailable", "error": "没有找到唯一可恢复的请求。请引用原请求后发送 continue。"}


def _resume_member(facade, root, current, actor, ownership):
    """Recheck the failed copy after taking the same ownership as a handoff."""
    from ..resident import record_domain
    from ..domain_ports import resident_domain_port

    owner = facade["resident_id"]
    if not ownership.enter_context(invariant_locks.family_reassignment_lock(owner, root)):
        raise ValueError("原请求正在转交或改派，请稍后核对承接成员。")
    ledger = get_lineage_data_store().family_relays.get(
        facade["lineage_id"], owner, sections=["reassignments"], messages=[root])
    attempts = ledger.get("reassignments", {}).get(root, [])
    if attempts and attempts[-1]["status"] != "relayed":
        raise ValueError("原请求的改派尚未完成或已撤回，不能恢复旧副本。")
    latest = request_status(facade, root)
    if any(latest.get(key) != current.get(key)
           for key in ("state", "resident_id", "member_message_id", "updated_at")):
        return False
    if not record_domain.find_resident(current["resident_id"]):
        raise ValueError("原接手成员已不可用，请先安排成员。")
    resident_domain_port.requeue(current["resident_id"], actor, current["member_message_id"],
                                 portal_reason="Family sender resumes the original relayed request")
    return True


def handle(facade: Mapping[str, Any], message_id: str) -> bool:
    """Repeatable after a crash. Selection is durable before any execution changes."""
    from ..resident import record_domain as resident_record_domain

    facade_id, lineage_id = resident_lineage.resident_id(facade), resident_lineage.lineage_id(facade)
    repository = resident_conversation_stream.get_repository()
    with ExitStack() as ownership, resident_record_domain.state_lock(facade_id):
        entry = records(facade, [message_id]).get(message_id)
        if entry is None:
            return False
        control = _state(repository, facade_id, message_id)
        if control["state"] != "queued":
            return True
        if entry.get("status") == "routing":
            # A replay may find either side of the root's retry transition.
            previous = _state(repository, facade_id, entry["request_message_id"])
            if previous["state"] == "failed":
                if _instant(previous.get("updated_at")) <= _instant(entry.get("requested_at")):
                    repository.reopen_input(facade_id, entry["request_message_id"])
                else:
                    repository.set_input_state(facade_id, message_id, "failed", error=previous.get("error"))
            elif previous["state"] in {"completed", "cancelled"}:
                repository.set_input_state(facade_id, message_id, "completed")
            return True
        if entry.get("status") not in {"selecting", "selected"}:
            # A saved observation or selection error needs no further dispatch.
            repository.set_input_state(facade_id, message_id, "completed")
            return True
        message = repository.message(facade_id, message_id)
        if entry["status"] == "selecting":
            entry = {"status": "selected", "requested_at": control.get("updated_at") or message["created_at"],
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
                            resumed = _resume_member(facade, root, current, str(message["author_id"]), ownership)
                            entry.update(status="observing", resumed=resumed)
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
        if (entry.get("status") != "routing" or not entry.get("request_message_id")
                or _state(resident_conversation_stream.get_repository(), facade["resident_id"], message_id)["state"] != "queued"):
            return None
        entries = get_lineage_data_store().family_relays.recoveries_for(facade["resident_id"], [entry["request_message_id"]])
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


def _route_source(router, message_id, original):
    """Only the witnessed Router task can speak for a facade request."""
    from ..resident import record_domain as resident_record_domain; from ..graph import paths as trigger_paths

    resident_id = router["resident_id"]
    repository = resident_conversation_stream.get_repository()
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
    return (facade, source[1]) if witnessed else None


def routed_request_completed(router, message_id, original):
    """A completed relay is evidence against asking the owner to replay the Router."""
    if (router.get("family") or {}).get("role") != "router":
        return False
    source = _route_source(router, message_id, original)
    if not source:
        return False
    facade, mid = source
    status = _request_statuses(facade, [mid], status_only=True)[mid]
    return bool(status.get("member_message_id") and status["state"] == "completed")


def route_task_failed(resident_id: str, message_id: str) -> None:
    """Project an admitted Router input's failure without requiring a Trigger Path."""
    from ..resident import record_domain as resident_record_domain

    router = resident_record_domain.find_resident(resident_id)
    if not router:
        return
    repository = resident_conversation_stream.get_repository()
    state = _state(repository, resident_id, message_id)
    if state["state"] != "failed":
        return
    original = repository.message(resident_id, message_id) or {}
    source = _route_source(router, message_id, original)
    if not source:
        return
    routing_failed({"occurred_at": original.get("created_at"), "payload": {
        "resident_id": source[0]["resident_id"], "message_id": source[1],
    }}, str((state.get("error") or {}).get("message") or "Family Router 执行失败"),
        error_code=str((state.get("error") or {}).get("code") or ""))


def routing_failed(event, error: str, *, node_id: str = "", error_code: str = ""):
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
    # An accepted input can precede both the relay follow-up and the
    # Router receipt. Give that exact copy precedence over a late failure.
    repository = resident_conversation_stream.get_repository()
    pending = relay_ledger.pending_relay_copy(facade, request_id)
    if pending and pending.get("initiated_by") and _state(repository, facade_id, request_id)["state"] == "queued":
        relay_reconciliation_port.reconcile_relay(facade_id, request_id, pending["member_id"], pending["initiated_by"])
        return
    with resident_record_domain.state_lock(facade_id):
        entries = get_lineage_data_store().family_relays.recoveries_for(facade_id, [request_id])
        related = [(mid, item) for mid, item in entries.items() if item.get("request_message_id") == request_id and item.get("route_occurrence")]
        if any(_instant(item["requested_at"]) > _instant(event.get("occurred_at"))
               for item in route_restorations(facade, [request_id]).get(request_id) or []):
            return
        if related and max(_instant(item.get("requested_at")) for _, item in related) > _instant(event.get("occurred_at")):
            return  # An earlier attempt cannot fail a newer retry.
        if request_id in relay_ledger.relay_links(facade, [request_id]) or _state(repository, facade_id, request_id)["state"] != "queued":
            return
        if _instant(repository.routing_retry_at(facade_id, request_id)) > _instant(event.get("occurred_at")):
            return
        failure = {"message": error}
        if error_code:
            failure["code"] = error_code
        repository.set_input_state(facade_id, request_id, "failed", error=failure)
        states = repository.input_statuses_by_id([(facade_id, mid) for mid, _ in related])
        for key, state in states.items():
            if state["state"] == "queued":
                repository.set_input_state(*key, "failed", error=failure)


def views(facade, entries):
    """Recovery commands on a page often refer to the same original request."""
    requests = list(dict.fromkeys(
        entry["request_message_id"] for entry in entries.values()
        if entry.get("request_message_id") and entry.get("status") in {"routing", "observing"}
    ))
    statuses = _request_statuses(facade, requests) if requests else {}
    result = {}
    for mid, entry in entries.items():
        original = entry.get("request_message_id") or ""
        item = {"state": "recovery", **entry, "original_message_id": original}
        if original and entry.get("status") in {"routing", "observing"}:
            current = statuses[original]
            item.update({key: value for key, value in current.items() if key != "state"})
            item["status"] = current["state"]
        result[mid] = item
    batch = relay_ledger.RelayBatch({})
    batch.load_records(rid for item in result.values() for rid in item.get("via") or [])
    for item in result.values():
        if "via" in item:
            item["via"] = [{"resident_id": rid, **batch.member_view(rid)} for rid in item["via"]]
    return result


def view(facade, entry):
    return views(facade, {None: entry})[None]
