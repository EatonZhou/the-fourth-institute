"""Relay ledger for Family facades."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Mapping

from management_common.clock import utc_now_iso

from ..resident import catalog as resident_catalog
from ..resident import conversation_stream as resident_conversation_stream
from ..resident.conversation_records import outcome_order
from ..resident import lineage as resident_lineage
from ..resident import mailbox as resident_mailbox
from ..resident import record_domain as resident_record_domain
from ..state_store import get_lineage_data_store
from .message_facts import text_parts
from .relay_marks import parse_relay_mark, relay_mark
from .relay_reference import MAX_RELAY_HOPS
from .roster import facade_ids, is_facade


def record_relay_link(facade: Mapping[str, Any], message_id: str, member_id: str, member_message_id: str) -> None:
    """Persist the verified link in the caller's admission transaction without publishing Chat."""
    store = get_lineage_data_store()
    with store.family_relays.transaction(resident_lineage.lineage_id(facade), resident_lineage.resident_id(facade), messages=[message_id]) as state:
        links = state.setdefault("links", {})
        links.setdefault(message_id, {
            "resident_id": member_id, "message_id": member_message_id, "relayed_at": utc_now_iso(),
        })
        (state.get("pending_deliveries") or {}).pop(message_id, None)


def pending_relay_copy(facade, message_id):
    """Find a marked candidate for reconciliation. Only intake can confirm it."""
    owner = facade["resident_id"]
    data = get_lineage_data_store().family_relays.get(
        facade["lineage_id"], owner, sections=["pending_deliveries"], messages=[message_id])
    pending = data.get("pending_deliveries", {}).get(message_id)
    if pending and pending.get("member_id") and pending.get("message_id"):
        repository = resident_conversation_stream.get_repository()
        if repository.message_business_ref(pending["member_id"], pending["message_id"]) == relay_mark(owner, message_id):
            return pending
    return None


def kept_notice(facade: Mapping[str, Any], message_id: str) -> bool:
    state = get_lineage_data_store().family_relays.get(resident_lineage.lineage_id(facade), resident_lineage.resident_id(facade), sections=["notices"], messages=[message_id])
    return message_id in (state.get("notices") or {})


def kept_notices(facade: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The notices the facade kept, oldest first, each with its text."""

    state = get_lineage_data_store().family_relays.get(resident_lineage.lineage_id(facade), resident_lineage.resident_id(facade), sections=["notices"])
    facade_id = resident_lineage.resident_id(facade)
    repository = resident_conversation_stream.get_repository()
    notices = state.get("notices") or {}
    messages = repository.selected_messages(facade_id, list(notices))
    kept = []
    for message_id, entry in sorted(notices.items(), key=lambda item: str(item[1].get("kept_at") or "")):
        message = messages.get(message_id) or {}
        text = "\n".join(text_parts(message)).strip()
        kept.append({"message_id": message_id, **dict(entry), "text": text})
    return kept


def relayed_outcomes(request_ids: Mapping[str, list[str]]) -> dict[str, dict[str, Any]]:
    """The latest outcome of each facade's requests, as its members finished them.

    ``request_ids`` maps Residents to the requests one sender made there; only
    facades with relays are answered.  A facade never runs a turn, so a request
    is answered when the member that took it finishes: the result is that
    member's input state under the facade request's ID, or ``{}`` while none
    has finished (decision_44cf587c1721). Activity display limits do not
    apply to completion order.
    """

    records = get_lineage_data_store().family_relays.links_for(request_ids)
    repository = resident_conversation_stream.get_repository()
    # Many requests pass the same facades and members: read each Resident once.
    outcomes: dict[str, dict[str, Any]] = {}
    for facade_id, links in records.items():
        batch = RelayBatch(links)
        carried: dict[tuple[str, str], str] = {}
        by_member: dict[str, list[str]] = {}
        for request_id in request_ids[facade_id]:
            link = links.get(str(request_id))
            if not isinstance(link, Mapping):
                continue
            # A nested Family's request is answered by the member that does the work.
            _, (member_id, member_message_id) = batch.holders[str(request_id)]
            if member_id and member_message_id:
                carried[(member_id, member_message_id)] = str(request_id)
                by_member.setdefault(member_id, []).append(member_message_id)
        latest: dict[str, Any] = {}
        if by_member:
            for member_id, member_state in repository.latest_notifiable_input_states_for_messages(by_member).items():
                request_id = carried.get((member_id, str(member_state.get("message_id") or "")))
                if request_id:
                    candidate = {**member_state, "message_id": request_id}
                    if outcome_order(candidate) > outcome_order(latest):
                        latest = candidate
        outcomes[facade_id] = latest
    return outcomes


def displaced_inputs(
    messages: Mapping[tuple[str, str], Mapping[str, Any]], *, for_update: bool = False,
) -> set[tuple[str, str]]:
    """Return exact copies superseded by a handoff, including nested Family copies.

    A business reference locates a candidate only. Require the recorded pair
    in the handoff history or an unfinished withdrawal of that exact copy.
    A retry locks the ledger until its queue transaction commits, so a new
    handoff must see the restored holder before admitting its replacement.
    """
    blocked = set()
    pending = {key: key for key in messages}
    for depth in range(MAX_RELAY_HOPS):
        sources = {}
        for original, child in pending.items():
            source = parse_relay_mark((messages.get(child) or {}).get("business_ref"))
            if source:
                sources.setdefault(source[0], []).append((source[1], child, original))
        if not sources:
            break
        pending = {}
        for owner, candidates in sorted(sources.items()):
            ledger = get_lineage_data_store().family_relays.get(
                None, owner, sections=["links", "reassignments"],
                messages=[mid for mid, _, _ in candidates], for_update=for_update,
            )
            for mid, child, original in candidates:
                link = ledger.get("links", {}).get(mid, {})
                attempts = ledger.get("reassignments", {}).get(mid, [])
                current = (link.get("resident_id"), link.get("message_id"))
                if any((old["resident_id"], old["message_id"]) == child
                       for old in link.get("reassigned_from") or []):
                    blocked.add(original)
                elif current == child:
                    # Accepted replacement already owns the request even
                    # while the Steward notification is being retried.
                    last = attempts[-1] if attempts else {}
                    if last.get("status") == "withdrawn" or (
                        last.get("status") == "pending" and not last.get("accepted")
                    ):
                        blocked.add(original)
                    else:
                        pending[original] = (owner, mid)
        if pending and depth + 1 < MAX_RELAY_HOPS:
            messages = resident_conversation_stream.get_repository().messages.stored_messages_many(
                list(pending.values()))
    return blocked


def relay_source_of(member_id: str, member_message_id: str) -> tuple[str, str] | None:
    """The facade message a member message carries, when the facade recorded that relay."""

    source = parse_relay_mark(
        resident_conversation_stream.get_repository().message_business_ref(member_id, member_message_id)
    )
    if source is None:
        return None
    facade = resident_record_domain.find_resident_for_admission(source[0])
    if not is_facade(facade):
        return None
    link = relay_links(facade, [source[1]]).get(source[1]) or {}
    if link.get("resident_id") != member_id or link.get("message_id") != member_message_id:
        return None
    return source


MAX_ACTIVITY_LINKS = 20


_moving_copy = ContextVar("family_moving_copy", default=None)


@contextmanager
def moving_copy(resident_id: str, message_id: str):
    """Withdrawing a queued copy during a handoff is local to that copy.

    The conversation writes its terminal alert synchronously. Keep the stored
    link for authorization and recovery, but do not announce this withdrawal
    as an outcome of the external request.
    """
    token = _moving_copy.set((resident_id, message_id))
    try:
        yield
    finally:
        _moving_copy.reset(token)


def relay_sources_of(member_id: str, member_message_id: str) -> list[tuple[str, str]]:
    """Every facade message a member message carries, innermost first.

    In a nested Family the inner facade's message was itself relayed from the
    outer facade, so the member's work answers both.
    """

    sources: list[tuple[str, str]] = []
    current = (member_id, member_message_id)
    while len(sources) < MAX_RELAY_HOPS and current != _moving_copy.get():
        source = relay_source_of(*current)
        if source is None or source in sources:
            break
        sources.append(source)
        current = source
    return sources


def relay_holder(resident_id: str, message_id: str) -> tuple[list[str], tuple[str, str]]:
    """Follow relays down from a message: the facades it passed and the Resident message that does the work.

    Until an inner facade's Router relays it, the inner facade holds it.
    """

    return RelayBatch({message_id: {"resident_id": resident_id, "message_id": message_id}}).holders[message_id]


class RelayBatch:
    """Relay graph facts for one projection; each Resident is read once."""

    def __init__(self, links: Mapping[str, Mapping[str, Any]], *, via=()) -> None:
        self.records: dict[str, dict[str, Any]] = {}
        self.holders = self.resolve_many(links, via)

    def load_records(self, owners):
        """Resolve only identity and display facts, including misses, once per read."""
        missing = set(owners) - self.records.keys()
        if missing:
            rows = resident_catalog.get_catalog().get_identity_records(missing)
            self.records.update({owner: {} for owner in missing})
            self.records.update({row["resident_id"]: row for row in rows})

    def facades(self, owners):
        owners = set(owners)
        self.load_records(owners)
        return facade_ids({owner: self.records[owner] for owner in owners if self.records[owner]})

    def resolve_many(self, links, via):
        holders = {mid: (list(via), (str(link.get("resident_id") or ""), str(link.get("message_id") or "")))
                   for mid, link in links.items()}
        active = dict(holders)
        for _ in range(MAX_RELAY_HOPS - len(via)):
            if not active:
                break
            owners = {owner for _, (owner, _) in active.values()}
            facades = self.facades(owners)
            requested = {}
            for path, (owner, message) in active.values():
                if owner not in path and owner in facades:
                    requested.setdefault(owner, set()).add(message)
            edges = get_lineage_data_store().family_relays.links_for(requested) if requested else {}
            following = {}
            for mid, (path, (owner, message)) in active.items():
                link = edges.get(owner, {}).get(message) or {}
                if owner not in path and link.get("resident_id") and link.get("message_id"):
                    following[mid] = ([*path, owner], (link["resident_id"], link["message_id"]))
            holders.update(following)
            active = following
        return holders

    def record(self, resident_id: str) -> dict[str, Any]:
        if resident_id not in self.records:
            self.load_records([resident_id])
        return self.records[resident_id]

    def member_view(self, resident_id: str) -> dict[str, str]:
        return {"title": str(self.record(resident_id).get("title") or "")}


def relay_activity(facade_id: str) -> dict[str, Any] | None:
    """The facade's work as seen by ``resident.work_started``: a member running one of its relayed messages.

    ``None`` when the Resident is not a facade.  Only the most recent relays
    are checked; an older relay still running is reported once a newer one
    finishes or when it is among the latest.
    """

    facade = resident_record_domain.find_resident(facade_id)
    if not is_facade(facade):
        return None
    links = get_lineage_data_store().family_relays.recent_links(facade_id, MAX_ACTIVITY_LINKS)
    repository = resident_conversation_stream.get_repository()
    batch = RelayBatch(dict(links))
    states = resident_mailbox.InputProjection(
        [holder for _, holder in batch.holders.values()], repository).states()
    for facade_message_id, (_, holder) in batch.holders.items():
        member_id, member_message_id = holder
        state = states.get(holder, {})
        if str(state.get("state") or "") == "running":
            return {
                "active": True,
                "message_id": facade_message_id,
                "started_at": str(state.get("updated_at") or ""),
                "status": "running",
                "member_resident_id": member_id,
            }
    return {"active": False}


def relay_links(facade: Mapping[str, Any], message_ids=None) -> dict[str, dict[str, Any]]:
    state = get_lineage_data_store().family_relays.get(resident_lineage.lineage_id(facade), resident_lineage.resident_id(facade), sections=["links"], messages=message_ids)
    return {
        str(key): dict(value)
        for key, value in (state.get("links") or {}).items()
        if isinstance(value, Mapping)
    }
