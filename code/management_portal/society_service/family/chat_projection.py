"""Chat projection for Family facades."""
from __future__ import annotations

import copy
from management_common.async_questions import answered_set
from management_common.resident_handoff_cards import selected_card
from typing import Any, Mapping

from .. import personal_history
from ..domain_ports import resident_domain_port
from .task_receipts import route_progress, route_progress_many
from ..input_progress import input_progress
from ..resident import catalog as resident_catalog
from ..resident import conversation_stream as resident_conversation_stream
from ..resident import lineage as resident_lineage
from ..resident import mailbox as resident_mailbox
from ..state_store import get_lineage_data_store
from . import activity as family_activity
from . import question_projection
from . import recovery as family_recovery
from .message_facts import INFO_MARKS
from .owners import recipients
from . import relay_ledger
from .relay_ledger import MAX_ACTIVITY_LINKS, RelayBatch, relay_holder
from .reply_lookup import relayed_reply
from .availability import role_availability
from .roster import (
    facade_configuration,
    family_members,
    family_roles,
    is_facade,
    is_relay_target,
)
from .routing_policy import projected_targets


def chat_presentation(facade: Mapping[str, Any]) -> dict[str, Any]:
    """What a facade's Chat says about its Family; empty for any other Resident.

    A facade never runs, so its Chat has no session of its own to show; until
    a message goes through it, the Chat says what the facade is and who is
    behind it.
    """

    family_id = str(facade_configuration(facade).get("family_id") or "")
    if family_id:
        roster = family_roles(family_id, for_display=True)
        if facade.get("resident_id") not in roster["facade"]:
            return {}
        member_ids = roster["member"]
    elif is_facade(facade):
        member_ids = family_members(facade)
    else:
        return {}
    titles = {r["resident_id"]: r.get("title") for r in resident_catalog.get_catalog().get_identity_records(member_ids)}
    members = [{"resident_id": rid, "title": titles.get(rid) or rid} for rid in member_ids]
    if not family_id:
        return {
            "family_id": "",
            "title": str(facade.get("title") or resident_lineage.resident_id(facade)),
            "members": members,
            "nodes": [{**member, "role": "member"} for member in members],
            "lineage_id": resident_lineage.lineage_id(facade),
        }
    with get_lineage_data_store().database.read() as connection:
        public_id = connection.execute("SELECT resource_id FROM families WHERE family_id=%s", (family_id,)).fetchone()["resource_id"]
    role_ids = roster["router"] + roster["steward"]
    role_records = {r["resident_id"]: r for r in resident_catalog.get_catalog().get_identity_records(role_ids)}
    has_contact = bool(recipients(facade, creator_only=True))
    roles = []
    for role in ("router", "steward"):
        for resident_id in roster[role] or [""]:
            record = role_records.get(resident_id) or {}
            availability = (role_availability(record)
                            if record else {"status": "unavailable", "reason": "角色不存在"})
            roles.append({"resident_id": resident_id, "title": str(record.get("title") or resident_id or role), "role": role,
                          "availability": availability})
    roles.extend({**member, "role": "member"} for member in members)
    return {
        "family_id": public_id,
        "title": str(facade.get("title") or resident_lineage.resident_id(facade)),
        "members": members,
        "nodes": roles,
        "alert_contact": {"status": "configured" if has_contact else "missing"},
        "lineage_id": resident_lineage.lineage_id(facade),
    }


def project_input_state(
    facade: Mapping[str, Any], message_id: str, state: dict[str, Any], *,
    include_progress: bool = False, include_context: bool = False,
) -> dict[str, Any]:
    """The external request follows its worker, not the facade's routing receipt.

    Keep the facade request identity and the worker's canonical reply IDs;
    GetMessage already resolves those replies through the facade projection.
    """

    facade_id = resident_lineage.resident_id(facade)
    _, holder = relay_holder(facade_id, message_id)
    if holder != (facade_id, message_id):
        projected = resident_domain_port._stored_resident_input_state(
            *holder, include_progress=include_progress, include_context=include_context,
        )
        return {**projected, "message_id": message_id}
    if include_context:
        # A facade has no Provider context before handing the request on.
        state = {**state, "in_context": False}
    if include_progress and state.get("state") == "queued":
        request = resident_conversation_stream.get_repository().message(facade_id, message_id)
        if request:
            shown = project_messages(facade, [request], input_states={message_id: "queued"})
            if shown[0].get("relay"):
                state = {**state, "progress": shown[0]["relay"]}
    return state


class _PageRelays:
    """A snapshot can show a history window different from the recent activity window."""

    def __init__(self):
        self.batch = RelayBatch({})
        self.links = {}
        self.states = {}

    def resolve(self, links):
        # Recheck changed targets (e.g. a concurrent reassignment). Only exact
        # matches may share the previous chain and its Mailbox state.
        missing = {mid: link for mid, link in links.items() if link != self.links.get(mid)}
        if missing:
            self.batch.holders.update(self.batch.resolve_many(missing, ()))
            self.links.update(missing)
        return self.batch

    def runtime_inputs(self, recent, repository):
        batch = self.resolve(recent)
        missing = [holder for mid in recent if (holder := batch.holders[mid][1]) not in self.states]
        if missing:
            self.states.update(resident_mailbox.InputProjection(missing, repository).states())
        return {mid: self.states[holder] for mid in recent
                if (holder := batch.holders[mid][1]) in self.states}


def project_snapshot(facade: Mapping[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
    """Show the facade Conversation like any Resident's: each request followed by the Family's reply.

    Each request carries its own progress (routing, its place in the member's
    queue, the member's live work), so several requests in flight each show
    theirs. Family-wide display activity is separate from that request state.
    """

    facade_id = resident_lineage.resident_id(facade)
    snapshot = family_activity.project_states({facade_id: snapshot})[facade_id]
    states = {
        str(item.get("message_id") or ""): str(item.get("state") or "")
        for item in snapshot.get("input_states") or []
        if isinstance(item, Mapping)
    }
    page = _PageRelays()
    snapshot["messages"] = _project_messages(facade, list(snapshot.get("messages") or []), states, page)
    # The facade's completed routing receipt is not the worker's outcome.
    # Reuse the already batched relay projection, without a per-message RPC.
    work = {str(message.get("message_id") or ""): message["relay"]["work"]
            for message in snapshot["messages"] if isinstance(message, Mapping)
            and isinstance(message.get("relay"), Mapping) and "work" in message["relay"]}
    snapshot["input_states"] = [
        {**item, "work": copy.deepcopy(work[item["message_id"]])}
        if item.get("message_id") in work else item
        for item in snapshot.get("input_states") or []
    ]
    snapshot.update(_project_runtime(facade, snapshot, states, page=page))
    snapshot["family_facade"] = {**facade_configuration(facade), **chat_presentation(facade)}
    return snapshot


ROUTING_STATE = "routing"


def _pending_review_views(facade, review_candidates):

    facade_id = resident_lineage.resident_id(facade)
    return route_progress(resident_lineage.lineage_id(facade), facade_id, review_candidates, review=True)


def project_messages(
    facade: Mapping[str, Any], messages: list[Any], *, input_states: Mapping[str, str] | None = None,
) -> list[Any]:
    """Each request keeps its sender and carries its relay; its member replies follow it as the facade's replies.

    Replies, intermediate outputs included, are read from the member
    Conversation on every projection, never copied.  With ``input_states``
    (a live snapshot) unfinished requests carry their progress, and a request
    still waiting for the Router carries ``relay.state == "routing"``.
    """

    return _project_messages(facade, messages, input_states, _PageRelays())


def _project_messages(facade, messages, input_states, page):
    facade_id = resident_lineage.resident_id(facade)
    message_ids = list(dict.fromkeys(str(m["message_id"]) for m in messages
                                    if isinstance(m, dict) and m.get("role") == "user" and m.get("message_id")))
    if not message_ids:
        return _with_member_positions(messages, resident_conversation_stream.get_repository())
    links = relay_ledger.relay_links(facade, message_ids)
    repository = resident_conversation_stream.get_repository()
    states = dict(input_states or {})
    unlinked = [(facade_id, str(message["message_id"])) for message in messages
                if isinstance(message, dict) and message.get("role") == "user" and message.get("message_id")
                and message["message_id"] not in links
                and (message["message_id"] not in states or states[message["message_id"]] == "failed")
                and not any(message.get(mark) for mark in INFO_MARKS)]
    state_details = repository.input_statuses_by_id(unlinked) if unlinked else {}
    if unlinked:
        states.update({message_id: value.get("state", "")
                       for (_, message_id), value in state_details.items()})
    recoveries = family_recovery.views(facade, {
        mid: item for mid, item in family_recovery.records(facade, message_ids).items()
        if states.get(mid) != "cancelled" or mid in links
    })
    selected = {mid: links[mid] for mid in message_ids if mid in links and mid not in recoveries}
    waiting = [m for m in messages if isinstance(m, dict) and m.get("role") == "user"
               and (input_states or {}).get(m.get("message_id")) == "queued" and m["message_id"] not in links
               and m["message_id"] not in recoveries and not any(m.get(mark) for mark in INFO_MARKS)]
    review_views = _pending_review_views(facade, [m["message_id"] for m in waiting])
    targets = projected_targets(facade, [m for m in waiting if m["message_id"] not in review_views])
    from .task_receipts import routing_finished_without_relay
    unconfirmed = routing_finished_without_relay(
        resident_lineage.lineage_id(facade), facade_id, [mid for mid, target in targets.items() if target == ""],
    ) if targets else set()
    page.batch.load_records(rid for rid in targets.values() if rid)
    projected = _relay_views(selected, repository, page, live=input_states is not None)
    by_worker = {}
    for relay, replies in projected.values():
        if relay.get("withdrawn") or not replies:
            continue
        worker = by_worker.setdefault(relay["resident_id"], {})
        for reply in replies:
            if reply["message_id"] not in worker:
                worker[reply["message_id"]] = copy.deepcopy(reply)
    _reply_controls(repository, by_worker)
    result: list[Any] = []
    shared_replies: dict[tuple[str, str], dict[str, Any]] = {}
    for message in messages:
        result.append(message)
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        message_id = str(message.get("message_id") or "")
        if (message_id not in links and states.get(message_id) == "cancelled"
                and not any(message.get(mark) for mark in INFO_MARKS)):
            result[-1] = _withdrawn_request(message)
            continue
        if message_id in recoveries:
            message["relay"] = recoveries[message_id]
            continue
        link = links.get(message_id)
        if not link:
            if states.get(message_id) == "failed" and not any(message.get(mark) for mark in INFO_MARKS):
                message["relay"] = {"state": "failed", "error":
                    state_details.get((facade_id, message_id), {}).get("error") or {}}
                continue
            if (input_states or {}).get(message_id) == "queued" and not any(message.get(mark) for mark in INFO_MARKS):
                if message_id in review_views:
                    message["relay"] = review_views[message_id]
                elif message_id in unconfirmed:
                    message["relay"] = {"state": "unconfirmed", "reason": "missing_relay"}
                elif targets[message_id] is None:
                    message["relay"] = {"state": "failed", "error": {"message": "原卡片的发出成员已不可用，未重新路由"}}
                elif direct := targets[message_id]:
                    # Match dispatch's frozen author policy, including Solo and
                    # question ownership, rather than announcing Router work.
                    message["relay"] = {"state": "delivering", "resident_id": direct, **page.batch.member_view(direct)}
                else:
                    message["relay"] = {"state": ROUTING_STATE}
            continue
        relay, reply_messages = projected[message_id]
        message["relay"] = relay
        if relay.get("withdrawn"):
            result[-1] = _withdrawn_request(message)
            continue
        channel = (message.get('origin') or {}).get('channel') if resident_domain_port.is_personal_mobile_message(facade, message) else None
        if channel:
            relay['request_channel'] = channel
        for reply in reply_messages:
            # Several original requests can share one Mailbox execution. The
            # reply remains one message, with all visible request associations.
            key = (str(relay.get("resident_id") or ""), str(reply.get("message_id") or ""))
            existing = shared_replies.get(key) if key[1] else None
            if existing is not None:
                requests = (existing.get("family_context") or existing["family_reply"])["request_message_ids"]
                if message_id not in requests:
                    requests.append(message_id)
                if channel:
                    (existing.get('family_context') or existing['family_reply'])['request_channel'] = channel
                continue
            shown = _facade_reply(facade_id, by_worker[key[0]][key[1]], relay, message_id, channel=channel, controls_ready=True)
            result.append(shown)
            if key[1]:
                shared_replies[key] = shown
    if message_ids:
        retries = repository.routing_retry_times(facade_id, message_ids)
        with get_lineage_data_store().database.read() as c:
            solos = {row['message_id']: row['solo_member_id'] for row in c.execute(
                "SELECT message_id,solo_member_id FROM family_chat_inputs i "
                "WHERE facade_id=%s AND message_id=ANY(%s) AND solo_member_id<>'' AND NOT EXISTS "
                "(SELECT 1 FROM family_residents r WHERE r.role='facade' AND r.resident_id=i.solo_member_id)", (facade_id, message_ids)
            ).fetchall()}
        for message in result:
            if isinstance(message, dict) and message.get("relay") and message.get("message_id") in retries:
                message["relay"]["routing_retry_at"] = retries[message["message_id"]]
            if (isinstance(message, dict) and message.get('relay') and message.get('message_id') in solos
                    and not answered_set(message) and not selected_card(message)
                    and not resident_domain_port.is_personal_mobile_message(facade, message)):
                message['relay']['solo_member_id'] = solos[message['message_id']]
    for message in result:
        if message.get('relay') and resident_domain_port.is_personal_mobile_message(facade, message):
            message['relay']['request_channel'] = message['origin']['channel']
    return _with_member_positions(result, repository)


def _with_member_positions(messages: list[Any], repository: Any) -> list[Any]:
    """Carry durable output order without scattering request blocks."""
    selected = []
    for index, message in enumerate(messages):
        if not isinstance(message, dict) or message.get("withdrawn"):
            continue
        source = message.get("family_reply") or message.get("family_context") or message.get("relay") or {}
        resident_id = str(source.get("resident_id") or "")
        message_id = str(source.get("grouped_into_message_id") or source.get("message_id") or "")
        if resident_id and message_id:
            selected.append((index, resident_id, message_id))
    positions = repository.message_positions([(resident, identity) for _, resident, identity in selected]) if selected else {}
    for index, resident, identity in selected:
        position = positions.get((resident, identity))
        if position is not None:
            messages[index] = {**messages[index], "family_position": {"resident_id": resident, "ordinal": position}}
    return messages


def _withdrawn_request(message: Mapping[str, Any]) -> dict[str, Any]:
    """Keep a facade's place in history without displaying the withdrawn body."""
    projected = {key: value for key, value in message.items()
                 if key not in {"content", "quote", "context_refs", "attachments", "input_media"}}
    return {**projected, "content_parts": [], "withdrawn": True}


def relayed_rounds(facade: Mapping[str, Any], message_ids: list[str]) -> dict[str, tuple[dict[str, Any], list[dict[str, Any]]]]:
    """For each relayed request: the member that took it and that member's replies.

    Requests not relayed yet are left out.
    """

    links = relay_ledger.relay_links(facade, message_ids)
    repository = resident_conversation_stream.get_repository()
    return _relay_views({mid: links[mid] for mid in message_ids if mid in links}, repository, _PageRelays())


ROUTING_PHASE = "family_routing"


WAITING_PHASE = "family_waiting"


def _project_runtime(
    facade: Mapping[str, Any], snapshot: Mapping[str, Any], input_states: Mapping[str, str], *, page=None,
) -> dict[str, Any]:
    """The facade's work state: a member running one of its requests, waiting for one, or the Router routing.

    The live activity belongs to each request (``relay.activities``), so the
    facade itself shows none.
    """

    base = dict(snapshot.get("state") or {})
    if base.get("work_state") == "finalization_failed":
        return {"state": base, "activities": []}
    repository = resident_conversation_stream.get_repository()
    waiting: tuple[str, str, str] | None = None
    recent = get_lineage_data_store().family_relays.recent_links(facade["resident_id"], MAX_ACTIVITY_LINKS)
    page = page or _PageRelays()
    states = page.runtime_inputs(recent, repository)
    batch = page.batch
    active = {batch.holders[mid][1][0] for mid, state in states.items() if state.get("state") in {"queued", "running"}}
    member_states = repository.states(active) if active else {}
    for facade_message_id, input_state in states.items():
        _, (member_id, member_message_id) = batch.holders[facade_message_id]
        state = str(input_state.get("state") or "")
        progress_id = str(input_state.get("grouped_into_message_id") or member_message_id)
        if state not in {"queued", "running"}:
            continue
        member_state = member_states.get(member_id)
        if member_state is None:
            continue
        if state == "running" and member_state.get("active_message_id") == progress_id:
            return {
                "state": {
                    **base,
                    "work_state": str(member_state.get("work_state") or "running"),
                    "work_phase": str(member_state.get("work_phase") or ""),
                    **({"error": str(member_state.get("error") or "")} if member_state.get("work_state") == "finalization_failed" else {}),
                    "active_message_id": facade_message_id,
                    "family_member": {"resident_id": member_id, **batch.member_view(member_id)},
                },
                "activities": [],
            }
        if state == "queued" and waiting is None:
            waiting = (facade_message_id, member_id, member_message_id)
    if waiting is not None:
        facade_message_id, member_id, _ = waiting
        return {"state": {
            **base, "work_state": "queued", "work_phase": WAITING_PHASE, "active_message_id": facade_message_id,
            "family_member": {"resident_id": member_id, **batch.member_view(member_id)},
        }, "activities": []}
    queued = [mid for mid, state in input_states.items() if state == "queued"]
    routed = relay_ledger.relay_links(facade, queued) if queued else {}
    unrelayed = [mid for mid in queued if mid not in routed]
    if not unrelayed:
        return {}
    relays = {str(message.get("message_id") or ""): message.get("relay") or {}
              for message in snapshot.get("messages") or [] if isinstance(message, Mapping)}
    unrelayed = [mid for mid in unrelayed if (relays.get(mid) or {}).get("state") != "unconfirmed"]
    if not unrelayed:
        return {}
    delivering = [relays[message_id] for message_id in unrelayed if (relays.get(message_id) or {}).get("state") == "delivering"]
    if len(delivering) < len(unrelayed):
        return {"state": {**base, "work_state": "queued", "work_phase": ROUTING_PHASE, "active_message_id": ""},
                "activities": []}
    # A quote can identify its recipient without the Router.
    member = delivering[0]
    return {"state": {
        **base, "work_state": "queued", "work_phase": WAITING_PHASE, "active_message_id": unrelayed[0],
        "family_member": {"resident_id": member["resident_id"], "title": str(member.get("title") or "")},
    }, "activities": []}


def projected_reply(facade: Mapping[str, Any], message_id: str, *, current_member_only: bool = False) -> dict[str, Any] | None:
    """A member message shown in the facade Conversation, as shown there, looked up by its message ID."""

    historical = personal_history.message(facade, message_id)
    if historical is not None:
        return historical
    found = relayed_reply(facade, message_id)
    if found is None or (current_member_only and not is_relay_target(facade, found["member_id"])):
        return None
    worker_id = found["worker_id"]
    batch = RelayBatch({})
    batch.load_records([worker_id, *found["via"]])
    relay = {"resident_id": worker_id, **batch.member_view(worker_id),
             "via": [{"resident_id": item, **batch.member_view(item)} for item in found["via"]]}
    channel = None
    if (facade.get("family") or {}).get("personal_ama_id"):
        source = resident_conversation_stream.get_repository().message(facade["resident_id"], found["request_message_id"]) or {}
        if resident_domain_port.is_personal_mobile_message(facade, source):
            channel = source["origin"]["channel"]
    return _facade_reply(resident_lineage.resident_id(facade), found["reply"], relay, found["request_message_id"], channel=channel)


def _relay_views(
    links: Mapping[str, Mapping[str, Any]], repository: Any,
    page: _PageRelays, *, live=False,
) -> dict[str, tuple[dict[str, Any], list[dict[str, Any]]]]:
    """Project selected rounds with one batched state/reply read, preserving input order."""
    if not links:
        return {}
    batch = page.resolve(links)
    rounds = resident_mailbox.InputProjection(
        [batch.holders[mid][1] for mid in links], repository).rounds(limit=question_projection.MAX_PROJECTED_REPLIES)
    page.states.update({key: row["input_state"] for key, row in rounds.items()})
    members = {}
    if live:
        unfinished = {rid for (rid, _), value in page.states.items()
                      if value.get("state") in {"queued", "running"}}
        if unfinished:
            members = repository.current_projections(unfinished)
    batch.load_records(str(item["resident_id"]) for link in links.values()
                       for item in link.get("reassigned_from") or [] if isinstance(item, Mapping) and item.get("resident_id"))
    question_projection.include_replies(rounds, repository)
    # A leaf in this relay graph may itself be a facade awaiting admission,
    # rather than a worker with executable input. Read those ledgers together
    # so outer conversations expose the real wait without replaying routing.
    queued = [(rid, mid) for (rid, mid), row in rounds.items() if row["input_state"].get("state") == "queued"]
    waiting_facades = batch.facades(rid for rid, _ in queued)
    pending_reviews = route_progress_many([
        (resident_lineage.lineage_id(batch.record(rid)), rid, mid) for rid, mid in queued if rid in waiting_facades
    ], review=True)
    result = {}
    for message_id, link in links.items():
        via, (member_id, member_message_id) = batch.holders[message_id]
        round_ = rounds[(member_id, member_message_id)]
        state = str(round_["input_state"].get("state") or "queued")
        relay: dict[str, Any] = {
            "resident_id": member_id, **batch.member_view(member_id),
            "message_id": member_message_id, "state": state,
            "relayed_at": str(link.get("relayed_at") or ""),
        }
        if "work" in round_["input_state"]:
            relay["work"] = copy.deepcopy(round_["input_state"]["work"])
        if state == "failed":
            relay["error"] = round_["input_state"].get("error") or {}
        group_id = str(round_["input_state"].get("grouped_into_message_id") or "")
        if group_id:
            relay["grouped_into_message_id"] = group_id
        if round_.get("withdrawn"):
            relay["withdrawn"] = True
        if via:
            relay["via"] = [{"resident_id": item, **batch.member_view(item)} for item in via]
        moved = [str(item.get("resident_id") or "") for item in link.get("reassigned_from") or [] if isinstance(item, Mapping)]
        if moved:
            relay["reassigned_from"] = [{"resident_id": item, **batch.member_view(item)} for item in moved if item]
        if live and state in {"queued", "running"}:
            relay.update(input_progress(repository, member_id, group_id or member_message_id, state, members))
        if review_view := pending_reviews.get((member_id, member_message_id)):
            # Controls refer to the request on its holding facade.
            relay.update({key: value for key, value in review_view.items() if key != "resident_id"})
        result[message_id] = relay, round_["replies"]
    return result


def _reply_controls(repository, by_worker):
    """Resolve controls against the original worker before projecting facade authorship."""
    selections, questions = {}, {}
    if by_worker:
        repository.project_tool_statuses((worker, reply) for worker, replies in by_worker.items() for reply in replies.values())
    for worker, replies in by_worker.items():
        for mid, reply in replies.items():
            for part in reply.get("content_parts") or []:
                if isinstance(part, dict) and part.get("type") == "resident_handoff_cards":
                    for card in part["cards"]:
                        selections.setdefault((worker, card["selection_message_id"]), []).append(card)
                if isinstance(part, dict) and part.get("type") == "async_questions":
                    questions.setdefault((worker, mid), []).append(part)
    if selections:
        submitted = repository.messages.stored_message_keys(list(selections))
        for key, cards in selections.items():
            for card in cards:
                card["submitted"] = key in submitted
    if questions:
        states = repository.question_set_states(list(questions), include_withdrawn=True)
        for key, parts in questions.items():
            state = states.get(key, "expired")
            if state != "open":
                for part in parts:
                    part["state"] = state


def _facade_reply(
    facade_id: str,
    reply: Mapping[str, Any],
    relay: Mapping[str, Any],
    request_message_id: str,
    *, channel: Mapping[str, str] | None = None, controls_ready=False,
) -> dict[str, Any]:
    # The batched path owns one detached copy per worker/message, consumed once.
    projected = dict(reply) if controls_ready else copy.deepcopy(dict(reply))
    if not controls_ready:
        _reply_controls(resident_conversation_stream.get_repository(), {
            relay["resident_id"]: {reply["message_id"]: projected},
        })
    origin = dict(projected.get("origin") or {})
    origin["sender"] = {"kind": "resident", "id": facade_id}
    projected.update(
        author_id=facade_id,
        origin=origin,
        reply_to_message_id=request_message_id,
        display_reply_to_message_id=request_message_id,
        family_reply={
            **({'request_channel': dict(channel)} if channel else {}),
            "resident_id": str(relay.get("resident_id") or ""),
            "title": str(relay.get("title") or ""),
            "message_id": str(reply.get("message_id") or ""),
            "via": list(relay.get("via") or []),
            **({"reassigned_from": list(relay["reassigned_from"])} if relay.get("reassigned_from") else {}),
            "request_message_id": request_message_id,
            "request_message_ids": [request_message_id],
            "response_input_message_id": str(reply.get("display_reply_to_message_id") or reply.get("reply_to_message_id") or ""),
        },
    )
    if reply.get("conversation_context"):
        # A received message is shown as itself, never as the facade's answer.
        projected["origin"] = copy.deepcopy(reply.get("origin") or {})
        projected["author_id"] = reply.get("author_id", "")
        projected.pop("display_reply_to_message_id", None)
        projected.pop("reply_to_message_id", None)
        if reply.get("reply_to_message_id"):
            projected["reply_to_message_id"] = reply["reply_to_message_id"]
        projected["conversation_context"] = {"request_message_id": request_message_id}
        projected["family_context"] = projected.pop("family_reply")
    return projected
