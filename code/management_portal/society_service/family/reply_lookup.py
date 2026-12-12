"""Reply lookup for Family facades."""
from __future__ import annotations

from typing import Any, Mapping

from management_common.async_questions import answered_set
from management_common.location_records import located_record

from ..resident import conversation_stream as resident_conversation_stream
from ..resident import lineage as resident_lineage
from ..resident import mailbox as resident_mailbox
from ..resident.conversation_records import message_from_storage
from ..state_store import get_lineage_data_store
from . import question_projection
from .relay_ledger import RelayBatch
from .relay_marks import parse_relay_mark
from .relay_reference import MAX_RELAY_HOPS
from .roster import is_facade, membership_projection


class _ReplyLookup:
    """One read's selected reply messages and current relay facts, never a global cache."""

    def __init__(self, repository, identities):
        self.repository = repository
        self.owners = repository.agent_data.message_agent_ids_many(identities)
        self.messages = {}
        self.groups = {}
        self.sources = {}
        self.edges = {}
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
        self.archived = self.archived_replies(parent_keys)
        self.groups.update(resident_mailbox.members_of_many(parent_keys, stored_messages=self.messages))
        self.unmarked_sources = {}
        self.load_unmarked_sources(parent_keys)
        marked = {source for message in self.messages.values() if message
                  if (source := parse_relay_mark(message.get('business_ref', ''))) is not None}
        self.load_edges(marked | {source for source in self.unmarked_sources.values() if source})

    def load_unmarked_sources(self, keys):
        wanted = {key for key in keys if key not in self.unmarked_sources
                  and (stored := self.messages.get(key)) and stored.get("role") == "user"
                  and not stored.get("business_ref")}
        if not wanted:
            return
        matches = {key: [] for key in wanted}
        with get_lineage_data_store().database.read() as connection:
            rows = connection.execute("""
                SELECT q.worker,q.input_id,e.resident_id,e.message_id
                FROM unnest(%s::text[], %s::text[]) q(worker,input_id)
                JOIN family_relay_entries e ON e.section='links' AND e.expires_at>now()
                  AND NOT (e.value ? 'archive') AND e.value->>'resident_id'=q.worker
                  AND e.value->>'message_id'=q.input_id
            """, tuple(map(list, zip(*wanted)))).fetchall()
        for row in rows:
            matches[(row["worker"], row["input_id"])].append((row["resident_id"], row["message_id"]))
        self.load_many(values[0] for values in matches.values() if len(values) == 1)
        for key, values in matches.items():
            source = values[0] if len(values) == 1 else None
            request = self.messages.get(source) or {}
            self.unmarked_sources[key] = source if request.get("role") == "user" else None

    def archived_replies(self, parents):
        # ResolveRelayedRequest persists the exact reviewer, review input and replies.
        # A review mark alone cannot expose another Resident's answer.
        keys = [key for key in dict.fromkeys(parents) if
                str((self.messages.get(key) or {}).get("business_ref") or "").startswith(
                    ("relay-review/", "family-review/", "duty/family-route_review"))]
        if not keys:
            return {}
        with get_lineage_data_store().database.read() as connection:
            rows = connection.execute("""
                SELECT q.worker, q.review, e.resident_id, e.message_id,
                       e.value->'archive'->'reply_message_ids' AS replies
                FROM unnest(%s::text[], %s::text[]) q(worker, review)
                JOIN family_relay_entries e ON e.section='links'
                 AND e.value->>'resident_id'=q.worker AND e.value->>'message_id'=q.review
                WHERE e.value ? 'archive'
            """, tuple(map(list, zip(*keys)))).fetchall()
        result = {}
        for row in rows:
            for reply in row["replies"] or ():
                key = (row["resident_id"], row["worker"], row["review"], reply)
                result.setdefault(key, []).append(row["message_id"])
        return result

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
            stored = self.messages[key] or {}
            mark = stored.get('business_ref', '')
            source = parse_relay_mark(mark)
            if not mark and stored.get('role') == 'user':
                # Older trace copies can lack the relay mark. The exact accepted
                # link used to render the facade round still identifies its input.
                self.load_unmarked_sources([key])
                source = self.unmarked_sources.get(key)
            valid = None
            if source is not None and is_facade(self.graph.record(source[0])):
                self.load_edges([source])
                link = self.edges[source]
                if (link.get('resident_id'), link.get('message_id')) == key:
                    valid = source
            self.sources[key] = valid
        return self.sources[key]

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
    return _reply_by_source(facade, clean, repository, lookup)


def _reply_by_source(facade, message_id, repository, lookup):
    """Invert one reply's durable relay chain, without visiting other requests.

    An identity lookup only finds candidates. Each edge requires a current
    accepted relay and must agree with any stored input mark. Reassignment
    therefore cannot make an old worker's output belong to the new worker.
    """
    facade_id = resident_lineage.resident_id(facade)
    matches = []
    owners = lookup.owners.get(message_id, [])
    grouped_sources = set()
    for worker_id in owners:
        reply = lookup.message(worker_id, message_id)
        if not reply or (reply.get("role") != "agent" and not reply.get("conversation_context")):
            continue
        reply_to = lookup.request_for(worker_id, reply)
        if not reply_to:
            continue
        if reply.get("role") == "agent" and reply.get("author_id") == worker_id:
            for request_id in lookup.archived.get((facade_id, worker_id, reply_to, message_id), ()):
                matches.append({"request_message_id": request_id, "member_id": worker_id,
                                "worker_id": worker_id, "via": [], "reply": reply})
        members = lookup.members(worker_id, reply_to)
        roots = [(worker_id, reply_to)]
        if members:
            projection = resident_mailbox.InputProjection([(worker_id, mid) for mid in members], repository)
            roots.extend(key for key, parent in projection.reply_sources().items() if parent == (worker_id, reply_to))
        for root in roots:
            current = root
            via = []
            seen = {current}
            for _ in range(MAX_RELAY_HOPS):
                source = lookup.source(*current)
                if source is None or source in seen:
                    break
                seen.add(source)
                if source[0] == facade_id:
                    if root != roots[0]:
                        grouped_sources.add((source[1], worker_id, reply_to, tuple(reversed(via))))
                    matches.append({"request_message_id": source[1], "member_id": current[0],
                                    "worker_id": worker_id, "via": list(reversed(via)), "reply": reply})
                    break
                via.append(source[0])
                current = source
    if not matches:
        return None
    routes = {(m["worker_id"], m["member_id"], tuple(m["via"])) for m in matches}
    if len(routes) != 1:
        return None
    ids = {m["request_message_id"] for m in matches}
    if len(ids) == 1:
        return matches[0]
    # Distinct originals can legitimately share one reply to a Mailbox group.
    # Each request must have been reached through an actual member of that group.
    if ids == {entry[0] for entry in grouped_sources} and len({entry[1:] for entry in grouped_sources}) == 1:
        return matches[0]
    return None
