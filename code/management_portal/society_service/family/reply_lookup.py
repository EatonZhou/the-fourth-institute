"""Reply lookup for Family facades."""
from __future__ import annotations

from typing import Any, Mapping

from management_common.async_questions import answered_set
from management_common.location_records import located_record

from ..resident import catalog as resident_catalog
from ..resident import conversation_stream as resident_conversation_stream
from ..resident import lineage as resident_lineage
from ..resident import mailbox as resident_mailbox
from ..resident.conversation_records import message_from_storage
from ..state_store import get_lineage_data_store
from . import question_projection
from .relay_ledger import RelayBatch, relay_links
from .relay_marks import parse_relay_mark
from .relay_reference import MAX_RELAY_HOPS
from .roster import is_facade, membership_projection


class _ReplyLookup:
    """One read's selected reply messages and current relay facts, never a global cache."""

    def __init__(self, repository, identities):
        self.repository = repository
        self.owners = repository.agent_data.chat.message_agent_ids_many(identities)
        self.messages = {}
        self.groups = {}
        self.sources = {}
        self.edges = {}
        self.carried = {}
        self.graph = RelayBatch({})
        by_owner = {}
        for identity, owners in self.owners.items():
            for owner in owners:
                by_owner.setdefault(owner, []).append(identity)
        self.load_many([(owner, identity) for owner, messages in by_owner.items() for identity in messages])
        # The replies often belong to the same input. Read those inputs once.
        self.load_many([(owner, parent) for owner, identities in by_owner.items() for identity in identities
                        if (parent := question_projection.reply_input(self.message(owner, identity)))])
        parents = [(owner, self.request_for(owner, self.message(owner, identity)))
                   for owner, messages in by_owner.items() for identity in messages]
        parent_keys = [(owner, identity) for owner, identity in parents if identity]
        self.load_many(parent_keys)
        self.groups.update(resident_mailbox.members_of_many(parent_keys, stored_messages=self.messages))
        self.inputs = {}
        for owner, parent in self.groups:
            self.inputs.setdefault(owner, set()).update((parent, *self.groups[owner, parent]))
        self.load_edges({source for message in self.messages.values() if message
                         if (source := parse_relay_mark(message.get('business_ref', ''))) is not None})

    def load_edges(self, sources):
        missing = [source for source in sources if source not in self.edges]
        with membership_projection(owner for owner, _ in missing):
            wanted = [(resident_lineage.lineage_id(record), owner, identity)
                      for owner, identity in missing
                      if is_facade(record := self.graph.record(owner))]
        self.edges.update({source: {} for source in missing})
        if not wanted:
            return
        with get_lineage_data_store().database.read() as connection:
            rows = connection.execute(
                "SELECT requested.resident_id,requested.message_id,"
                "relay.value AS link "
                "FROM unnest(%s::text[],%s::text[],%s::text[]) "
                "requested(lineage_id,resident_id,message_id) "
                "JOIN family_relay_entries relay USING(lineage_id,resident_id,message_id) "
                "WHERE relay.section='links' AND relay.expires_at>now()",
                tuple(list(column) for column in zip(*wanted)),
            ).fetchall()
        for row in rows:
            link = located_record(row['link']) if row['link'] is not None else {}
            if isinstance(link, Mapping):
                self.edges[(row['resident_id'], row['message_id'])] = link

    def load(self, owner, identities):
        self.load_many([(owner, identity) for identity in identities])

    def load_many(self, requests):
        missing = list(dict.fromkeys(key for key in requests if key not in self.messages))
        if missing:
            found = self.repository.messages.stored_messages_many(missing)
            self.messages.update({key: found.get(key) for key in missing})

    def message(self, owner, identity):
        self.load(owner, [identity])
        stored = self.messages[(owner, identity)]
        return message_from_storage(stored) if stored is not None else None

    def request_for(self, owner, reply):
        identity = question_projection.reply_input(reply)
        seen = set()
        while identity and identity not in seen:
            seen.add(identity)
            answer = self.message(owner, identity)
            source = answered_set(answer)
            if not source or (self.messages.get((owner, identity)) or {}).get("business_ref"):
                break
            question = self.message(owner, source)
            parent = question_projection.reply_input(question)
            if not parent or not question_projection.direct_answer(owner, answer, question, self.message(owner, parent)):
                break
            identity = parent
        return identity

    def members(self, owner, identity):
        key = (owner, identity)
        if key not in self.groups:
            self.groups[key] = resident_mailbox.members_of({'resident_id': owner}, identity)
        return self.groups[key]

    def source(self, owner, identity):
        key = (owner, identity)
        if key not in self.sources:
            self.load(owner, [identity])
            source = parse_relay_mark((self.messages[key] or {}).get('business_ref', ''))
            valid = None
            if source is not None and is_facade(self.graph.record(source[0])):
                self.load_edges([source])
                link = self.edges[source]
                if (link.get('resident_id'), link.get('message_id')) == key:
                    valid = source
            self.sources[key] = valid
        return self.sources[key]

    def legacy_carried(self, facade):
        """Legacy edges only for the selected replies' actual inputs.

        Missing relay marks still require the accepted ledger, but unrelated
        workers and inputs cannot own these selected messages. Keep ledger
        order for ambiguous historical identities and shared groups.
        """
        facade_id = resident_lineage.resident_id(facade)
        if facade_id in self.carried:
            return self.carried[facade_id]
        inputs = self.inputs
        carried = {}
        if inputs:
            links = relay_links(facade)
            member_ids = {str(link.get('resident_id') or '') for link in links.values()}
            missing = member_ids - self.graph.records.keys()
            missing.discard('')
            if missing:
                records = {item['resident_id']: item for item in
                           resident_catalog.get_catalog().get_identity_records(missing)}
                self.graph.records.update({rid: records.get(rid, {}) for rid in missing})
            with membership_projection(member_ids):
                for request_id, link in links.items():
                    member_id = str(link.get('resident_id') or '')
                    message_id = str(link.get('message_id') or '')
                    if not is_facade(self.graph.record(member_id)) and message_id not in inputs.get(member_id, ()):
                        continue
                    via, (worker_id, worker_message_id) = self.graph.holder(member_id, message_id)
                    if worker_message_id in inputs.get(worker_id, ()):
                        carried.setdefault(worker_id, {})[worker_message_id] = (request_id, member_id, via)
        self.carried[facade_id] = carried
        return carried


def relayed_replies(facade: Mapping[str, Any], message_ids) -> dict[str, dict[str, Any]]:
    """Selected replies, validating every relay edge with shared request-local facts."""
    facade_id = resident_lineage.resident_id(facade)
    return {identity: reply for (_, identity), reply in
            relayed_replies_many({facade_id: facade}, {facade_id: message_ids}).items()}


def relayed_replies_many(facades, requests):
    """Validate selected replies across facades using one request-local lookup."""
    wanted = {place: list(dict.fromkeys(str(identity or '').strip() for identity in identities
                                       if str(identity or '').strip())) for place, identities in requests.items()
              if facades.get(place) is not None}
    with membership_projection(wanted):
        lookup = _ReplyLookup(resident_conversation_stream.get_repository(),
                              list(dict.fromkeys(identity for identities in wanted.values() for identity in identities)))
        return {(place, identity): found for place, identities in wanted.items() for identity in identities
                if (found := _relayed_reply(facades[place], identity, lookup)) is not None}


def relayed_reply(facade: Mapping[str, Any], message_id: str) -> dict[str, Any] | None:
    return relayed_replies(facade, [message_id]).get(str(message_id or '').strip())


def _relayed_reply(facade: Mapping[str, Any], message_id: str, lookup) -> dict[str, Any] | None:
    """A member message shown in the facade Conversation: the request it answers, who took it, and the message.

    Every Agent message a member writes answering a relayed request shows,
    intermediate outputs included.  ``member_id`` is the Family's member that
    took the request; ``worker_id`` the Resident that wrote the message, which
    differs in a nested Family, reached ``via`` its facades.
    """

    clean = str(message_id or "")
    if not clean:
        return None
    repository = resident_conversation_stream.get_repository()
    found = _reply_by_source(facade, clean, repository, lookup)
    if found is not None:
        return found
    # Historical inputs can lack relay marks. Preserve their projection,
    # sharing graph facts across requests rather than hydrating every path.
    carried = lookup.legacy_carried(facade)
    # A message lives in one Conversation: each Resident doing the Family's work is read once.
    for worker_id, requests in carried.items():
        reply = lookup.message(worker_id, clean)
        if reply is None or (reply.get("role") != "agent" and not reply.get("conversation_context")):
            continue
        reply_to = lookup.request_for(worker_id, reply)
        found = requests.get(reply_to)
        if found is None:
            members = lookup.members(worker_id, reply_to)
            candidates = [(worker_id, item) for item in requests if item in members]
            sources = resident_mailbox.InputProjection(candidates, repository).reply_sources()
            found = next((requests[key[1]] for key, source in sources.items() if source[1] == reply_to), None)
        if found is None:
            continue
        request_id, member_id, via = found
        return {"request_message_id": request_id, "member_id": member_id, "worker_id": worker_id,
                "via": via, "reply": reply}
    return None


def _reply_by_source(facade, message_id, repository, lookup):
    """Invert one reply's durable relay chain, without visiting other requests.

    An identity lookup only finds candidates. Every edge must be both the
    input's stored mark and the facade's current accepted relay. Reassignment
    therefore cannot make an old worker's output belong to the new worker.
    """
    facade_id = resident_lineage.resident_id(facade)
    matches = []
    owners = lookup.owners.get(message_id, [])
    if len(owners) != 1:
        # Repeated identities across Chats retain the ledger's original
        # ordering; a global candidate lookup must not choose their owner.
        return None
    for worker_id in owners:
        reply = lookup.message(worker_id, message_id)
        if not reply or (reply.get("role") != "agent" and not reply.get("conversation_context")):
            continue
        reply_to = lookup.request_for(worker_id, reply)
        if not reply_to:
            continue
        members = lookup.members(worker_id, reply_to)
        if members:
            # Mixed legacy/current marks in a shared group cannot establish
            # the ledger's chosen request from just one reverse chain.
            return None
        current = (worker_id, reply_to)
        via = []
        seen = {current}
        for _ in range(MAX_RELAY_HOPS):
            source = lookup.source(*current)
            if source is None or source in seen:
                break
            seen.add(source)
            if source[0] == facade_id:
                matches.append({"request_message_id": source[1], "member_id": current[0],
                                "worker_id": worker_id, "via": list(reversed(via)), "reply": reply})
                break
            via.append(source[0])
            current = source
    return matches[0] if len(matches) == 1 else None
