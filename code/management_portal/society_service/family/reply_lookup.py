"""Reply lookup for Family facades."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from typing import Any, Mapping

from management_common.async_questions import answered_set

from ..resident import conversation_stream as resident_conversation_stream
from ..resident import lineage as resident_lineage
from ..resident import mailbox as resident_mailbox
from ..resident.conversation_records import message_from_storage
from ..state_store import get_lineage_data_store
from . import question_projection
from .relay_ledger import RelayBatch
from .relay_marks import parse_relay_mark
from .relay_reference import MAX_RELAY_HOPS
from .roster import membership_projection


class _ReplyLookup:
    """One read's selected reply messages and current relay facts, never a global cache."""

    def __init__(self, repository, wanted):
        self.repository = repository
        targets = defaultdict(set)
        for facade, identities in wanted.items():
            for mid in identities:
                targets[mid].add(facade)
        self.owners = repository.agent_data.message_agent_ids_many(list(targets))
        self.messages = {}
        self.decoded = {}
        self.unmarked_sources = {}
        self.edges = {}
        self.graph = RelayBatch({})
        self.parents = self.reply_parents()
        self.archived = self.archived_replies(self.parents.values())
        self.roots = self.group_roots()
        destinations = defaultdict(set)
        for (_, mid), parent in self.parents.items():
            for root in self.roots[parent]:
                destinations[root].update(targets[mid])
        self.routes = self.trace_routes(destinations)

    def load_many(self, requests):
        missing = list(dict.fromkeys(key for key in requests if key not in self.messages))
        if missing:
            found = self.repository.messages.stored_messages_many(missing)
            self.messages.update({key: found.get(key) for key in missing})

    def message(self, key):
        if key not in self.decoded:
            stored = self.messages[key]
            self.decoded[key] = message_from_storage(stored) if stored is not None else None
        return self.decoded[key]

    def reply_parents(self):
        """Resolve direct answers one question depth at a time across all replies."""
        keys = [(owner, mid) for mid, owners in self.owners.items() for owner in owners]
        self.load_many(keys)
        parents = {key: (key[0], parent) for key in keys
                   if (reply := self.message(key))
                   and (reply.get("role") == "agent" or reply.get("conversation_context"))
                   and (parent := question_projection.reply_input(reply))}
        pending = set(parents.values())
        direct = {}
        visited = set()
        while pending:
            visited.update(pending)
            self.load_many(pending)
            questions = {key: (key[0], source) for key in pending
                         if (answer := self.messages[key]) and not answer.get("business_ref")
                         and (source := answered_set(answer))}
            self.load_many(questions.values())
            requests = {key: (key[0], mid) for key, question in questions.items()
                        if (mid := question_projection.reply_input(self.message(question)))}
            self.load_many(requests.values())
            pending = set()
            for key, request in requests.items():
                if question_projection.direct_answer(
                    key[0], self.message(key), self.message(questions[key]), self.message(request),
                ):
                    direct[key] = request
                    if request not in visited:
                        pending.add(request)
        for key, parent in parents.items():
            seen = set()
            while parent in direct and parent not in seen:
                seen.add(parent)
                parent = direct[parent]
            parents[key] = parent
        return parents

    def group_roots(self):
        """A group reply follows only those members still sharing its outcome."""
        parents = list(dict.fromkeys(self.parents.values()))
        groups = resident_mailbox.members_of_many(parents)
        members = [(owner, mid) for (owner, _), ids in groups.items() for mid in ids]
        sources = resident_mailbox.InputProjection(members, self.repository).reply_sources() if members else {}
        roots = {key: [key] for key in parents}
        for parent, identities in groups.items():
            for mid in identities:
                key = (parent[0], mid)
                if key != parent and sources.get(key) == parent:
                    roots[parent].append(key)
        return roots

    def trace_routes(self, destinations):
        """Batch each hop, stopping at requested facades. A mark alone grants no access."""
        paths = {root: [root] for root in destinations}
        routes = {root: {} for root in destinations}
        for _ in range(MAX_RELAY_HOPS):
            if not paths:
                break
            keys = {path[-1] for path in paths.values()}
            self.load_many(keys)
            self.load_unmarked_sources(keys)
            sources = {}
            for key in keys:
                mark = (self.messages[key] or {}).get("business_ref")
                source = parse_relay_mark(mark) if mark else self.unmarked_sources.get(key)
                if source:
                    sources[key] = source
            self.load_edges(set(sources.values()))
            following = {}
            for root, path in paths.items():
                current = path[-1]
                source = sources.get(current)
                if not source or source in path:
                    continue
                edge = self.edges[source]
                if (edge.get("resident_id"), edge.get("message_id")) != current:
                    continue
                if source[0] in destinations[root]:
                    via = tuple(owner for owner, _ in reversed(path[1:]))
                    routes[root].setdefault(source[0], (source[1], current[0], via))
                if len(routes[root]) < len(destinations[root]):
                    following[root] = [*path, source]
            paths = following
        return routes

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
                JOIN lineage_nodes n ON n.node_id=e.resident_id AND n.lineage_id=e.lineage_id
            """, tuple(map(list, zip(*wanted)))).fetchall()
        for row in rows:
            matches[(row["worker"], row["input_id"])].append((row["resident_id"], row["message_id"]))
        unique = {key: values[0] for key, values in matches.items() if len(values) == 1}
        facades = self.graph.facades(owner for owner, _ in unique.values())
        self.load_many(source for source in unique.values() if source[0] in facades)
        for key in wanted:
            source = unique.get(key)
            request = self.messages.get(source) or {}
            if source and source[0] in facades and request.get("role") == "user":
                # The inverse lookup already checked both endpoints, expiry
                # and current Lineage. Do not fetch that same link again.
                self.edges.setdefault(source, {"resident_id": key[0], "message_id": key[1]})
                self.unmarked_sources[key] = source
            else:
                self.unmarked_sources[key] = None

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
        facades = self.graph.facades(owner for owner, _ in missing)
        requested = defaultdict(set)
        for owner, mid in missing:
            if owner in facades:
                requested[owner].add(mid)
        links = get_lineage_data_store().family_relays.links_for(requested) if requested else {}
        for owner, mid in missing:
            edge = links.get(owner, {}).get(mid)
            self.edges[(owner, mid)] = edge if isinstance(edge, Mapping) else {}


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
        lookup = _ReplyLookup(resident_conversation_stream.get_repository(), wanted)
        return {(place, identity): found for place, identities in wanted.items() for identity in identities
                if (found := _reply_by_source(facades[place], identity, lookup)) is not None}


def relayed_reply(facade: Mapping[str, Any], message_id: str) -> dict[str, Any] | None:
    return relayed_replies(facade, [message_id]).get(str(message_id or '').strip())


def _reply_by_source(facade, message_id, lookup):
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
        key = (worker_id, message_id)
        parent = lookup.parents.get(key)
        if not parent:
            continue
        reply = lookup.message(key)
        if reply.get("role") == "agent" and reply.get("author_id") == worker_id:
            for request_id in lookup.archived.get((facade_id, worker_id, parent[1], message_id), ()):
                matches.append({"request_message_id": request_id, "member_id": worker_id,
                                "worker_id": worker_id, "via": [], "reply": reply})
        for root in lookup.roots[parent]:
            route = lookup.routes[root].get(facade_id)
            if route:
                request_id, member_id, via = route
                if root != parent:
                    grouped_sources.add((request_id, worker_id, parent[1], via))
                matches.append({"request_message_id": request_id, "member_id": member_id,
                                "worker_id": worker_id, "via": list(via), "reply": reply})
    if not matches:
        return None
    routes = {(m["worker_id"], m["member_id"], tuple(m["via"])) for m in matches}
    if len(routes) != 1:
        return None
    ids = {m["request_message_id"] for m in matches}
    if len(ids) == 1:
        return deepcopy(matches[0])
    # Distinct originals can legitimately share one reply to a Mailbox group.
    # Each request must have been reached through an actual member of that group.
    if ids == {entry[0] for entry in grouped_sources} and len({entry[1:] for entry in grouped_sources}) == 1:
        return deepcopy(matches[0])
    return None
