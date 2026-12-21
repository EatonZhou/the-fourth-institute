"""Chat reads: the messages of an Agent's trace, from its message projection."""
from __future__ import annotations

import json
from itertools import islice
from collections import OrderedDict
from collections.abc import Iterable, Sequence
from copy import deepcopy
from threading import Lock
from typing import Any

from management_common.state.notifications import GenerationCache, generations
from management_common.location_records import located_record
from management_common.provider.interactions import INTERACTIVE_TOOL_NAMES

from .data_messages import chat_role
from .data_segments import read_segment_contents, read_segments
from .sequence_storage import member_positions_sql
from .record_values import in_batches
from .data_traces import PROVIDER_TURN_SQL, trace_id
from ..conversation_projection import CHAT_PREDICATE, TYPED_BY_USER
from ..message_projection import chat_display_parts, chat_neighbors, chat_search_key, chat_text_matches
from ..message_projection import content_text, inline_message_text, project_message, unwrap_message, wrap_message
from ..chat import position_index as chat_position_index


# An Agent's Chat is not stored apart from its trace: it is the trace's
# message Segments (``CHAT_SEGMENT``) and notices after its last context
# reset, in trace order, as the trace's message projection places them
# (chat_position_index).  A message's position (``ordinal``) is its trace position.
# A message that waits in a Resident's Mailbox is not here yet: it enters
# the trace when it is delivered.
# A Chat message is the trace Segment that carries it: its metadata holds the
# message (``{"message": {...}}``).  The queries that find messages in
# Segments use ``CHAT_PREDICATE``, so that the partial indexes of
# agent_data_tables apply; its statistics objects size their lookups.


# A projected message Chat shows: every one but a final answer Segment
# repeating a message that an earlier Segment of its trace carries.
def _shown_position(table: str, sequence_column: str) -> str:
    return (
        "NOT (position.source_kind='segment' AND position.message_kind='final_answer' AND EXISTS ("
        f"SELECT 1 FROM {table} earlier WHERE earlier.{sequence_column}=position.{sequence_column} "
        "AND earlier.source_kind='segment' AND earlier.message_id=position.message_id "
        "AND earlier.ordinal<position.ordinal))"
    )


SHOWN_KEY_POSITION = _shown_position("chat_message_positions", "sequence_key")
SHOWN_POSITION = _shown_position("chat_positions", "sequence_id")
# A projected message's metadata, read from its Segment or its notice.
def _position_metadata(source_id: str, *, prefix: str = "") -> str:
    return (
        "CASE WHEN position.source_kind='segment' "
        f"THEN (SELECT metadata_json FROM {prefix}segments WHERE segment_id={source_id}) "
        f"ELSE (SELECT metadata FROM {prefix}agent_artifact_records WHERE operation_id={source_id}) END"
    )


POSITION_METADATA = _position_metadata("position.source_id")
KEY_POSITION_METADATA = _position_metadata("position_id(position.source_key)")
# The row Chat reads build a message from (``ChatReads.messages_from_rows``).
_POSITION_ROW = (
    "position.ordinal, position.source_id AS segment_id, position.segment_type, position.created_at, "
    f"position.actor_ref AS created_by_actor_ref, {POSITION_METADATA} AS metadata_json"
)


def interaction_filter(metadata, *, include_results=False):
    """Predicate for Chat projections. Bind the shared interactive tool names as text[]."""
    types = "('tool_call','tool_result')" if include_results else "('tool_call')"
    return (
        f"EXISTS (SELECT 1 FROM jsonb_array_elements(COALESCE(({metadata})#>'{{message,parts}}', '[]'::jsonb)) "
        f"part WHERE part->>'type' IN {types} AND part->>'tool_name'=ANY(%s::text[]))"
    )


CHAT_COUNT_SQL = (
    "SELECT COUNT(*) AS count FROM chat_message_positions position "
    "WHERE position.sequence_key=sequence_key_of(%s) AND position.ordinal<=%s "
    f"AND {SHOWN_KEY_POSITION}"
)


def chat_payload(segment_id: object, metadata_json: object, content: Any = "") -> dict[str, Any]:
    """The message a Chat Segment carries, with that Segment's identity."""

    metadata = located_record(metadata_json or {})
    return project_message(segment_id, metadata.get("message") or {}, content)


def chat_floor(connection: Any, sequence_id: str) -> int:
    row = connection.execute("SELECT chat_floor FROM sequences WHERE sequence_id=%s", (sequence_id,)).fetchone()
    return int(row["chat_floor"]) if row else 0


def chat_floors(connection: Any, sequence_ids: Iterable[str]) -> dict[str, int]:
    rows = connection.execute(
        "SELECT sequence_id,chat_floor AS ordinal FROM sequences WHERE sequence_id=ANY(%s) AND chat_floor>0",
        (list(sequence_ids),),
    ).fetchall()
    return {str(row["sequence_id"]): int(row["ordinal"]) for row in rows}


def chat_rows(
    connection: Any,
    sequence_id: str,
    *,
    after: int = 0,
    before: int | None = None,
    limit: int = 0,
    user_only: bool = False,
    sender: str = "",
    headers_only: bool = False,
) -> list[Any]:
    """Chat members between two trace positions, oldest first: the newest ``limit`` of them.

    ``sender`` keeps only the inputs that User typed.  The trace's
    projection must be current (``chat_traces``).
    """

    if not sequence_id:
        return []
    clauses = ["position.sequence_key=(SELECT sequence_key_of(%s))", "position.ordinal>%s"]
    parameters: list[Any] = [sequence_id, int(after)]
    if before is not None:
        clauses.append("position.ordinal<%s")
        parameters.append(int(before))
    if user_only or sender:
        clauses.append("position.segment_type='input'")
    if sender:
        clauses.append("lower(position.actor_ref)=lower(%s)")
        parameters.append(sender)
        clauses.append(TYPED_BY_USER.format(metadata=KEY_POSITION_METADATA))
    clauses.append(SHOWN_KEY_POSITION)
    limit_clause = "LIMIT %s" if limit else ""
    if limit:
        parameters.append(int(limit))
    query = (
        f"SELECT {_POSITION_ROW} FROM (SELECT position_id(position.source_key) AS source_id,"
        " position.* FROM chat_message_positions position "
        f"WHERE {' AND '.join(clauses)} ORDER BY position.ordinal DESC {limit_clause}) position"
    )
    if headers_only:
        # Unpack just the addressing fields of the same shown occurrences.
        # The metadata can contain large tool arguments and attachment lists.
        query = (
            f"SELECT page.ordinal, header.* FROM ({query}) page "
            "CROSS JOIN LATERAL jsonb_to_record(page.metadata_json->'message') AS header("
            "message_id text,role text,author_id text,origin jsonb,recipients jsonb,released_with text) "
            "ORDER BY page.ordinal"
        )
    else:
        query += " ORDER BY position.ordinal"
    return list(connection.execute(query, parameters).fetchall())


def chat_member(connection: Any, sequence_id: str, message_id: str) -> Any | None:
    """A message's newest shown position in a trace, wherever it stands there.

    The trace's projection must be current: readers bring it current
    first (``chat_traces``), writers under the trace lock (``current_member``).
    """

    if not sequence_id or not message_id:
        return None
    return connection.execute(
        f"SELECT {_POSITION_ROW} FROM chat_positions position "
        "WHERE position.message_id=%s AND position.sequence_id=%s "
        f"AND {SHOWN_POSITION} ORDER BY position.ordinal DESC LIMIT 1",
        (message_id, sequence_id),
    ).fetchone()


def current_member(connection: Any, sequence_id: str, message_id: str) -> Any | None:
    """``chat_member`` in a write, the trace locked and its projection brought current first."""

    if sequence_id:
        chat_position_index.bring_current(connection, sequence_id)
    return chat_member(connection, sequence_id, message_id)


def _shown_member(connection: Any, sequence_id: str, message_id: str) -> Any | None:
    """A message's position while it is in the trace's Chat (after the last reset)."""

    row = chat_member(connection, sequence_id, str(message_id or "").strip())
    if row is None or int(row["ordinal"]) <= chat_floor(connection, sequence_id):
        return None
    return row


def message_contents(connection: Any, identities: Sequence[str]) -> dict[str, Any]:
    contents = read_segment_contents(connection, identities)
    remaining = [item for item in identities if item not in contents]
    if remaining:
        for row in connection.execute("SELECT operation_id,COALESCE(content,to_jsonb(''::text)) AS content FROM agent_artifacts WHERE kind='notice' AND operation_id=ANY(%s)", (remaining,)).fetchall():
            contents[str(row["operation_id"])] = row["content"]
    return contents


def _chat_input_contents(connection: Any, metadata: dict[str, Any]) -> dict[str, Any]:
    """Locate an unwrapped message body inside a recorded Provider input."""
    # Older Harness continuations transformed the Chat member in place.
    # Follow only provider composition edges with the same message identity;
    # stop at the admitted message, including any edits made before admission.
    recovered = {sid: facts["message"]["message_id"] for sid, facts in metadata.items()
                 if facts.get("author") == "agent_harness"
                 and facts.get("kind") in {"provider_input", "effective_provider_input"}
                 and (facts.get("message") or {}).get("message_id")}
    body_ids = {sid: sid for sid in metadata}
    if recovered:
        origins = connection.execute("""
            WITH RECURSIVE inputs(target_id, message_id, segment_id) AS (
                SELECT target_id, message_id, target_id FROM unnest(%s::text[], %s::text[]) AS t(target_id,message_id)
                UNION
                SELECT i.target_id, i.message_id, s.segment_id FROM inputs i
                JOIN segment_relation_ids r ON r.target_segment_id=i.segment_id
                JOIN segments s ON s.segment_id=r.source_segment_id
                WHERE r.relation_type='transformed_from'
                  AND r.operation_type IN ('provider_input.compose','agent_harness.prepare_invocation','provider_input.append')
                  AND s.metadata_json#>>'{message,message_id}'=i.message_id
            )
            SELECT i.target_id, i.segment_id FROM inputs i JOIN segments s USING(segment_id)
            WHERE i.segment_id<>i.target_id
              AND coalesce(s.metadata_json->>'kind','') NOT IN ('provider_input','effective_provider_input','appended_provider_input')
            """, (list(recovered), list(recovered.values()))).fetchall()
        for row in origins:
            body_ids[row["target_id"]] = row["segment_id"]
    bodies = message_contents(connection, list(dict.fromkeys(body_ids.values())))
    contents = {sid: bodies[source] for sid, source in body_ids.items()}
    unwrapped = {}
    for segment_id, facts in metadata.items():
        if segment_id in recovered or facts.get("kind") not in {"provider_input", "effective_provider_input", "appended_provider_input"}:
            continue
        if (facts.get("message") or {}).get("role") != "user":
            continue
        text = content_text(contents[segment_id])
        if unwrap_message(text) == text:
            unwrapped[segment_id] = text
    if not unwrapped:
        return contents
    sources = connection.execute("""
        SELECT direct.target_segment_id AS target_id,
               original.segment_id AS source_id, original.metadata_json->'message' AS facts
        FROM segment_relation_ids direct
        LEFT JOIN segment_relation_ids composed ON composed.target_segment_id = direct.source_segment_id
            AND direct.operation_type = 'agent_harness.prepare_invocation'
            AND composed.relation_type = 'transformed_from'
            AND composed.operation_type = 'provider_input.compose'
        JOIN segments original ON original.segment_id = COALESCE(composed.source_segment_id, direct.source_segment_id)
        WHERE direct.target_segment_id = ANY(%s)
          AND direct.relation_type = 'transformed_from'
          AND (direct.operation_type IN ('provider_input.compose', 'provider_input.append')
               OR composed.source_segment_id IS NOT NULL)
        """, (list(unwrapped),)).fetchall()
    sources = [s for s in sources if (s["facts"] or {}).get("message_id")
               == metadata[s["target_id"]]["message"].get("message_id")]
    bodies.update(read_segment_contents(connection, [s["source_id"] for s in sources if s["source_id"] not in bodies]))
    for source in sources:
        target_id = source["target_id"]
        original = bodies[source["source_id"]]
        facts = source["facts"] or {}
        # The accepted Segment identifies the current body, including the
        # recorded file substitutions used when it was prepared for tools.
        body = unwrap_message(content_text(original))
        candidates = [body]
        if facts.get("parts_encoding") == "inline-v1" and facts.get("file_references"):
            accepted = project_message(source["source_id"], facts, original)
            candidates.insert(0, inline_message_text(accepted["content_parts"], facts["file_references"]))
        bounded = "\n" + unwrapped[target_id] + "\n"
        for candidate in dict.fromkeys(candidates):
            if candidate and "\n" + candidate + "\n" in bounded:
                contents[target_id] = wrap_message(candidate)
                break
    return contents


def group_source_members(connection: Any, sequence_id: str, message_ids: Sequence[str]) -> list[Any]:
    return group_source_members_for_traces(connection, [(sequence_id, message) for message in message_ids])


def group_source_members_for_traces(connection: Any, requests: Sequence[tuple[str, str]]) -> list[Any]:
    """Accepted sources of groups in this trace, oldest grouping operation first.

    A consumed source has no current ordinal. Its content stays immutable;
    the latest recorded grouping owns the current grouping. Start from the
    indexed message identities, never a scan of the rendered trace.
    """
    if not requests:
        return []
    sequence_ids = list(dict.fromkeys(sequence for sequence, _ in requests))
    message_ids = list(dict.fromkeys(message for _, message in requests))
    return list(connection.execute(
            "SELECT source.segment_id,source.metadata_json,member.ordinal AS group_ordinal,member.sequence_id AS trace_sequence_id, "
            "source.metadata_json#>>'{message,message_id}' AS member_id, "
            "target.metadata_json#>>'{message,message_id}' AS group_id "
            "FROM (SELECT segment_id,metadata_json FROM segments "
            f"WHERE {CHAT_PREDICATE} AND metadata_json#>>'{{message,message_id}}'=ANY(%s) OFFSET 0) source "
            "JOIN LATERAL (SELECT target_segment_id,created_at FROM segment_relation_ids relation "
            "WHERE relation.source_segment_id=source.segment_id AND relation.operation_type='message.group' OFFSET 0) relation ON TRUE "
            "JOIN LATERAL (SELECT metadata_json FROM segments WHERE segment_id=relation.target_segment_id OFFSET 0) target ON TRUE "
            "JOIN LATERAL (WITH RECURSIVE versions(segment_id) AS ("
            "SELECT relation.target_segment_id UNION SELECT revision.target_segment_id "
            "FROM versions JOIN segment_relation_ids revision ON revision.source_segment_id=versions.segment_id "
            "WHERE revision.relation_type IN ('transformed_from','merged_from')) "
            "SELECT member.ordinal,member.sequence_id FROM versions JOIN segments current USING(segment_id) "
            f"CROSS JOIN LATERAL {member_positions_sql('current.segment_key')} member WHERE member.sequence_id=ANY(%s) "
            "AND EXISTS (SELECT 1 FROM unnest(%s::text[],%s::text[]) requested(sequence_id,message_id) "
            "WHERE requested.sequence_id=member.sequence_id "
            "AND requested.message_id=source.metadata_json#>>'{message,message_id}') "
            "AND current.metadata_json#>>'{message,message_id}'=target.metadata_json#>>'{message,message_id}') member ON TRUE "
            "ORDER BY relation.created_at,member.ordinal,source.segment_id",
            (message_ids, sequence_ids, [sequence for sequence, _ in requests], [message for _, message in requests]),
        ).fetchall())


def _before_retraction(connection: Any, rows: Sequence[Any]) -> list[dict[str, Any]]:
    """Chat rows, a retracted message's row carrying the version it replaced."""

    rows = [dict(row) for row in rows]
    retracted = [
        str(row["segment_id"]) for row in rows
        if (located_record(row["metadata_json"] or {}).get("message") or {}).get("retracted_at")
    ]
    if not retracted:
        return rows
    previous = {str(row["target_segment_id"]): row for row in connection.execute(
        "SELECT relation.target_segment_id, segment.segment_id, segment.metadata_json AS metadata_json "
        "FROM segment_relation_ids relation JOIN segments segment ON segment.segment_id=relation.source_segment_id "
        "WHERE relation.relation_type='transformed_from' AND relation.target_segment_id=ANY(%s)",
        (retracted,),
    ).fetchall()}
    for row in rows:
        source = previous.get(str(row["segment_id"]))
        if source is not None:
            row.update(segment_id=source["segment_id"], metadata_json=source["metadata_json"])
    return rows


_QUESTION_CANDIDATES = (
    "WITH batch AS (SELECT sequence_id, source_kind, source_id, segment_type, message_id "
    " FROM chat_positions WHERE (sequence_id, source_kind, source_id) > (%s, %s, %s) "
    " ORDER BY sequence_id, source_kind, source_id LIMIT %s) "
    "SELECT batch.sequence_id, batch.source_kind, batch.source_id, agent.agent_id, batch.message_id, "
    "batch.segment_type='model' AND batch.source_kind='segment' AND batch.message_id IS NOT NULL "
    "AND EXISTS (SELECT 1 FROM segments segment JOIN payloads_read payload ON payload.payload_key=segment.payload_key "
    " WHERE segment.segment_id=batch.source_id AND EXISTS (SELECT 1 FROM unnest(%s::bytea[]) marker "
    " WHERE position(marker IN payload.body) > 0)) AS candidate "
    "FROM batch LEFT JOIN agent_trace_ids agent ON agent.trace_sequence_id=batch.sequence_id "
    "ORDER BY batch.sequence_id, batch.source_kind, batch.source_id"
)

class _UncachedDecorations(Exception):
    """Return this projection directly after a failed or oversized read."""


class ChatReads:
    """Reads of Agent Chats, each over a current message projection."""

    def __init__(self, database: Any) -> None:
        self.database = database
        self._trace_cache = GenerationCache()
        self._decoration_cache = OrderedDict()
        self._decoration_lock = Lock()

    def message_agent_ids_many(self, message_ids: Sequence[str]) -> dict[str, list[str]]:
        """Candidate owners of selected identities; each still needs visibility validation."""
        found = {}
        with self.database.read() as connection:
            for chunk in in_batches(list(dict.fromkeys(message_ids))):
                rows = connection.execute(
                    "SELECT DISTINCT position.message_id,agent.agent_id FROM chat_positions position "
                    "JOIN agent_trace_ids agent ON agent.trace_sequence_id=position.sequence_id "
                    "WHERE position.message_id=ANY(%s) "
                    "ORDER BY position.message_id,agent.agent_id", (chunk,),
                ).fetchall()
                for row in rows:
                    found.setdefault(str(row['message_id']), []).append(str(row['agent_id']))
        return found

    def chat_traces(self, agent_ids: Sequence[str]) -> dict[str, str]:
        """Each Agent's trace, its message projection current; an Agent that never had one is left out.

        Chat reads only the projection (chat_position_index).  A trace whose
        mark is behind its Sequence row is rebuilt from the locked trace
        first.  Called in a read, it uses that read's connection, and a
        rebuild joins its transaction: the read's next statements see it.  A
        snapshot must open after it.
        """
        requested = sorted({str(item) for item in agent_ids if str(item)})
        if self.database._current_connection() is not None:
            return self._read_chat_traces(requested)
        schema = self.database.schema
        clock = generations(self.database.dsn)
        agent_keys = tuple(f"{schema}:trace:{agent}" for agent in requested)

        def read_ids():
            with self.database.read() as c:
                return {row["agent_id"]: row["sequence_id"] for chunk in in_batches(requested)
                        for row in c.execute("SELECT a.agent_id,s.sequence_id FROM agents a JOIN sequences s "
                                             "ON s.sequence_key=a.trace_sequence_key WHERE a.agent_id=ANY(%s)",
                                             (list(chunk),))}

        traces = self._trace_cache.read(("trace_ids", tuple(requested)), agent_keys, read_ids, clock=clock)
        ids = tuple(sorted(set(traces.values())))
        if ids:
            def refresh():
                with self.database.read() as c:
                    behind = [row["sequence_id"] for chunk in in_batches(ids)
                              for row in c.execute(f"SELECT sequence_id FROM sequences s WHERE sequence_id=ANY(%s) "
                                                   f"AND ({chat_position_index.BEHIND})", (list(chunk),))]
                self._bring_current(behind)

            self._trace_cache.read(("current", ids), tuple(f"{schema}:sequence:{seq}" for seq in ids),
                                   refresh, clock=clock)
        return traces.copy()

    def _read_chat_traces(self, requested):
        with self.database.read() as connection:
            traces, behind = self.trace_revisions_in(connection, requested)
        self._bring_current(behind)
        return traces

    @staticmethod
    def trace_revisions_in(connection, requested):
        traces: dict[str, str] = {}
        behind: list[str] = []
        for chunk in in_batches(requested):
            for row in connection.execute(
                "SELECT agent.agent_id, s.sequence_id AS trace_sequence_id, "
                f"{chat_position_index.BEHIND} AS behind FROM agents agent "
                "JOIN sequences s ON s.sequence_key=agent.trace_sequence_key WHERE agent.agent_id=ANY(%s)", (list(chunk),),
            ).fetchall():
                traces[str(row["agent_id"])] = str(row["trace_sequence_id"])
                if row["behind"]:
                    behind.append(str(row["trace_sequence_id"]))
        return traces, behind

    def _chat_trace(self, agent_id: str) -> str:
        return self.chat_traces([agent_id]).get(str(agent_id), "")

    def _bring_current(self, sequence_ids: Iterable[str]) -> None:
        for sequence_id in sequence_ids:
            self.database.write(lambda connection, sequence_id=sequence_id: (
                chat_position_index.bring_current(connection, sequence_id)
            ))

    def bring_chat_current(self) -> None:
        """Bring every Agent trace's message projection current, before a listing reads them all."""
        if self.database._current_connection() is not None:
            self._refresh_all()
            return
        schema = self.database.schema
        self._trace_cache.read(None, (f"{schema}:sequence:*", f"{schema}:trace:*"), self._refresh_all,
                               clock=generations(self.database.dsn))

    def _refresh_all(self):
        with self.database.read() as connection:
            behind = chat_position_index.lagging(connection)
        self._bring_current(behind)

    def messages_from_rows(self, rows: Sequence[Any]) -> list[dict[str, Any]]:
        if not rows:
            return []
        with self.database.read() as connection:
            messages = self._bodies(connection, rows)
            return self._decorate(connection, messages)

    @staticmethod
    def _bodies(connection, rows):
        metadata = {row["segment_id"]: row["metadata_json"] or {} for row in rows}
        contents = _chat_input_contents(connection, metadata)
        return [chat_payload(row["segment_id"], row["metadata_json"], contents[row["segment_id"]]) for row in rows]

    def _decorate(self, connection, messages):
        ambient = self.database._current_connection()
        if ambient is not None and ambient.in_transaction:
            return self.decorate_messages(connection, messages)
        return self._cached_decorations(connection, messages)

    def _cached_decorations(self, connection, messages):
        clock = generations(self.database.dsn)
        schema = self.database.schema
        # Watch whole domains only during discovery. Each saved value depends
        # on its own message, occurrence, work attempts and provider route.
        guard = clock.snapshot(*(f"{schema}:{domain}:*" for domain in (
            "chat_display", "chat_position", "chat_input", "chat_execution", "trace", "chat_route")))
        if guard is None:
            return self.decorate_messages(connection, messages)
        fields = ("segment_id", "message_id", "role", "execution_id", "recipients",
                  "usage", "generation_source", "conversation_position")
        seeds = [{k: m[k] for k in fields if k in m} for m in messages]
        keys = [json.dumps(seed, sort_keys=True, separators=(",", ":")) for seed in seeds]
        overlays = {}
        with self._decoration_lock:
            for key in keys:
                saved = self._decoration_cache.get(key)
                if saved is not None and clock.current(saved[0]):
                    overlays[key] = saved[1]
                    self._decoration_cache.move_to_end(key)
        missing = {key: deepcopy(seed) for key, seed in zip(keys, seeds) if key not in overlays}
        if missing:
            dependencies = self._apply_decorations(connection, list(missing.values()))
            for key, overlay in missing.items():
                sid, mid = overlay["segment_id"], overlay["message_id"]
                deps = dependencies[sid] | {f"chat_display:{sid}", f"chat_position:{mid}", f"chat_input:{mid}"}
                token = clock.snapshot(*(f"{schema}:{dep}" for dep in deps))
                if (token and clock.current(guard) and overlay.get("execution_annotations_status") != "unavailable"
                        and len(json.dumps(overlay, ensure_ascii=False)) <= 8192):
                    with self._decoration_lock:
                        self._decoration_cache[key] = token, overlay
                        self._decoration_cache.move_to_end(key)
                        if len(self._decoration_cache) > 2048:
                            self._decoration_cache.popitem(last=False)
            overlays.update(missing)
        for message, key in zip(messages, keys):
            message.update(deepcopy(overlays[key]))
        return messages

    def decorate_messages(self, connection: Any, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Attach occurrence, artifact and Execution facts to the decoded Chat bodies."""
        self._apply_decorations(connection, messages)
        return messages

    @staticmethod
    def _apply_decorations(connection, messages):
        from ..chat.execution_annotations import annotate_messages
        from ..chat.reply_placement import message_placements

        identities = [message["segment_id"] for message in messages]
        placements = {row["segment_id"]: row for row in message_placements(
            connection, identities, [m.get("message_id", "") for m in messages])}
        extras = {row["segment_id"]: located_record(row["chat_display"]) for row in connection.execute(
            "SELECT segment_id,chat_display FROM segments WHERE segment_id=ANY(%s) AND chat_display IS NOT NULL "
            "UNION ALL SELECT operation_id,chat_display FROM agent_artifacts "
            "WHERE operation_id=ANY(%s) AND chat_display IS NOT NULL", (identities, identities),
        )}
        for message in messages:
            sid = message["segment_id"]
            row = placements.get(sid)
            if row:
                message["conversation_position"] = {"resident_id": row["agent_id"], "ordinal": int(row["ordinal"])}
                if row["context_request"]:
                    message["conversation_context"] = {"request_message_id": row["context_request"]}
            message.update(extras.get(sid, {}))
            if (row and row["display_request"] and row["agent_id"] == row["author_agent"]
                    and message.get("role") == "agent" and message.get("execution_id") and not message.get("recipients")):
                message["display_reply_to_message_id"] = row["display_request"]
        deps = annotate_messages(connection, messages)
        for sid, row in placements.items():
            deps[sid].add(f"trace:{row['agent_id']}")
        return deps

    def displayed_chat_message_ids(self, agent_id: str) -> list[str]:
        """The messages a clear now would end, oldest first, without their bodies."""

        sequence_id = self._chat_trace(agent_id)
        with self.database.read() as connection:
            if not sequence_id:
                return []
            floor = chat_floor(connection, sequence_id)
            return [
                str(row["message_id"])
                for row in connection.execute(
                    "SELECT position.message_id FROM chat_positions position "
                    "WHERE position.sequence_id = %s AND position.ordinal > %s "
                    f"AND {SHOWN_POSITION} ORDER BY position.ordinal",
                    (sequence_id, floor),
                ).fetchall()
            ]

    def read_chat_messages(
        self,
        agent_id: str,
        *,
        limit: int = 0,
    ) -> list[dict[str, Any]]:
        """The Agent's Chat, oldest first; the newest ``limit`` messages when given."""

        sequence_id = self._chat_trace(agent_id)
        with self.database.read() as connection:
            if not sequence_id:
                return []
            return self.messages_from_rows(chat_rows(
                connection, sequence_id, after=chat_floor(connection, sequence_id),
                limit=max(0, int(limit)),
            ))

    def read_chat_messages_many(
        self, agent_ids: Sequence[str], *, limit: int = 0, interactive_only: bool = False,
    ) -> dict[str, list[dict[str, Any]]]:
        """Read current Chats together, retaining each trace's occurrence order.

        With ``limit`` each Chat contributes its newest ``limit`` messages, as ``read_chat_messages`` does.
        """
        requested = list(dict.fromkeys(agent_ids))
        messages = {agent_id: [] for agent_id in requested}
        traces, rows = self._chat_rows_many(requested, limit, interactive_only)
        projected = self.messages_from_rows(rows)
        by_trace: dict[str, list[dict[str, Any]]] = {}
        for row, message in zip(rows, projected):
            by_trace.setdefault(str(row["sequence_id"]), []).append(message)
        messages.update({agent_id: by_trace.get(trace, []) for agent_id, trace in traces.items()})
        return messages

    def search_chat_messages(self, agent_ids, needle, *, offset, limit):
        """Search in display order, preserving neighbors in *trace* order.

        Message timestamps are wire strings, not the normalized SQL timestamps.
        Rank by those headers before fetching any bodies. Only the selected
        page needs placements, execution annotations, usage and artifact links.
        """
        candidates = []
        for batch in in_batches(list(dict.fromkeys(agent_ids)), 50):
            traces, rows = self._chat_rows_many(batch, headers_only=True)
            by_trace = {}
            for row in rows:
                by_trace.setdefault(row["sequence_id"], []).append(row)
            for agent_id in batch:
                history = by_trace.get(traces.get(agent_id), [])
                candidates.extend((header, agent_id, history, i) for i, header in enumerate(history))
        candidates.sort(key=lambda item: chat_search_key(item[0]), reverse=True)
        with self.database.read() as connection:
            hits = self._search_hits(connection, candidates, needle)
            # A cursor beyond the end must still give an empty page.
            for _ in range(offset):
                if next(hits, None) is None:
                    return {"results": [], "has_more": False}
            results = list(islice(hits, limit))
            has_more = next(hits, None) is not None
            if results:
                self._decorate(connection, [hit["message"] for hit in results])
        return {"results": results, "has_more": has_more}

    def _search_hits(self, connection, candidates, needle):
        # Do not carry tool arguments and attachment lists in the sort. Read
        # immutable sources by occurrence identity only for the batch in hand.
        for batch in in_batches(candidates, 128):
            rows = connection.execute(
                f"SELECT source_id AS segment_id, {POSITION_METADATA} AS metadata_json "
                "FROM unnest(%s::text[], %s::text[]) WITH ORDINALITY "
                "AS position(source_id, source_kind, n) ORDER BY n",
                ([h["segment_id"] for h, *_ in batch], [h["source_kind"] for h, *_ in batch]),
            ).fetchall()
            for (_, rid, history, index), message in zip(batch, self._bodies(connection, rows), strict=True):
                if chat_text_matches(chat_display_parts(message), needle, role=message.get("role")):
                    yield {"resident_id": rid, "message": message, **chat_neighbors(history, index)}

    def _chat_rows_many(self, requested, limit=0, interactive_only=False, *, headers_only=False):
        if not requested:
            return {}, []
        traces = self.chat_traces(requested)
        if not traces:
            return {}, []
        with self.database.read() as connection:
            floors = chat_floors(connection, traces.values())
            newest = max(0, int(limit))
            # Select the same visible window first. Only tool calls need payloads
            # for the pending request list. Ordinary dialogue never leaves the DB.
            condition = ""
            if interactive_only:
                condition = "WHERE NOT position.reply_candidate AND " + interaction_filter(POSITION_METADATA)
            fields = _POSITION_ROW
            if headers_only:
                fields = ("position.source_id AS segment_id, position.source_kind, position.message_id, "
                          f"({POSITION_METADATA})#>>'{{message,created_at}}' AS created_at")
            rows = connection.execute(
                "WITH requested AS (SELECT * FROM unnest(%s::text[], %s::bigint[]) "
                "AS wanted(sequence_id, floor)) "
                f"SELECT requested.sequence_id, {fields} "
                "FROM requested JOIN sequences s USING(sequence_id) CROSS JOIN LATERAL ("
                "SELECT position_id(position.source_key) AS source_id,position.* FROM chat_message_positions position "
                "WHERE position.sequence_key=s.sequence_key "
                f"AND position.ordinal>requested.floor AND {SHOWN_KEY_POSITION} "
                + ("ORDER BY position.ordinal DESC LIMIT %s" if newest else "OFFSET 0")
                + f") position {condition} ORDER BY requested.sequence_id, position.ordinal",
                (list(traces.values()), [floors.get(trace, 0) for trace in traces.values()],
                 *([newest] if newest else []), *([sorted(INTERACTIVE_TOOL_NAMES)] if interactive_only else [])),
            ).fetchall()
        return traces, rows

    def read_chat_messages_through_turn(
        self,
        agent_id: str,
        message_ids: Sequence[object],
        *,
        limit: int,
        include_turn: bool = True,
    ) -> list[dict[str, Any]]:
        """The last ``limit`` messages up to the turn of the newest of ``message_ids``.

        The turn ends where the next user message begins. With include_turn=False,
        stop strictly before the requested input (for stateless API history).
        """

        requested = list(dict.fromkeys(
            str(value or "").strip()
            for value in message_ids
            if str(value or "").strip()
        ))
        if not requested:
            return []
        sequence_id = self._chat_trace(agent_id)
        with self.database.read() as connection:
            if not sequence_id:
                return []
            floor = chat_floor(connection, sequence_id)
            target = connection.execute(
                "SELECT MAX(position.ordinal) AS ordinal FROM chat_positions position "
                "WHERE position.message_id = ANY(%s) AND position.sequence_id = %s "
                f"AND {SHOWN_POSITION}",
                (requested, sequence_id),
            ).fetchone()
            target_ordinal = int(target["ordinal"] or 0) if target else 0
            if target_ordinal <= floor:
                return []
            if not include_turn:
                reset = connection.execute(
                    "SELECT COALESCE(MAX(p.ordinal),0) AS ordinal FROM positioned_operations p "
                    "JOIN agent_operations o USING(operation_id) WHERE p.sequence_id=%s "
                    "AND o.kind='provider_context_reset' AND p.ordinal < %s",
                    (sequence_id, target_ordinal),
                ).fetchone()
                floor = max(floor, int(reset["ordinal"]))
                return self.messages_from_rows(chat_rows(
                    connection, sequence_id, after=floor, before=target_ordinal,
                    limit=max(1, int(limit)),
                ))
            following = connection.execute(
                "SELECT position.ordinal FROM chat_positions position "
                "WHERE position.sequence_id = %s AND position.segment_type = 'input' AND position.ordinal > %s "
                f"AND {SHOWN_POSITION} ORDER BY position.ordinal LIMIT 1",
                (sequence_id, target_ordinal),
            ).fetchone()
            return self.messages_from_rows(chat_rows(
                connection, sequence_id, after=floor,
                before=int(following["ordinal"]) if following else None,
                limit=max(1, int(limit)),
            ))

    def read_chat_headers(
        self, agent_id: str, *, limit: int, before_message_id: str = "",
    ) -> list[dict[str, Any]]:
        """Addressing of a visible page in trace order. Never cross a missing anchor."""
        trace = self._chat_trace(agent_id)
        if not trace:
            return []
        with self.database.read() as connection:
            floor = chat_floor(connection, trace)
            before = None
            if before_message_id:
                anchor = chat_member(connection, trace, before_message_id)
                if not anchor or anchor["ordinal"] <= floor:
                    return []
                before = anchor["ordinal"]
            rows = chat_rows(connection, trace, after=floor, before=before,
                             limit=max(1, int(limit)), headers_only=True)
            return [dict(row) for row in rows]

    def read_chat_message_page(
        self,
        agent_id: str,
        *,
        before_ordinal: int | None = None,
        after_ordinal: int = 0,
        limit: int,
        include_annotations: bool = True,
    ) -> dict[str, Any]:
        """The newest Chat messages between two trace positions.

        ``ordinals`` lists each returned message's trace position, in the
        same order, for streams that keep their own read or delivery positions.
        """
        safe_limit = max(1, int(limit))
        boundary = int(before_ordinal) if before_ordinal is not None else None
        if boundary is not None and boundary <= 0:
            raise ValueError("Chat message page boundary must be positive")
        lower = int(after_ordinal or 0)
        if lower < 0:
            raise ValueError("Chat message page lower boundary must not be negative")
        sequence_id = self._chat_trace(agent_id)
        with self.database.read() as connection:
            rows = chat_rows(
                connection, sequence_id, after=max(lower, chat_floor(connection, sequence_id)),
                before=boundary, limit=safe_limit + 1,
            ) if sequence_id else []
            has_more = len(rows) > safe_limit
            selected_rows = rows[1:] if has_more else rows
            messages = self._bodies(connection, selected_rows) if selected_rows else []
            if include_annotations and messages:
                self._decorate(connection, messages)
        return {
            "messages": messages,
            "ordinals": [int(row["ordinal"]) for row in selected_rows],
            "next_before_ordinal": (
                int(selected_rows[0]["ordinal"])
                if has_more and selected_rows
                else None
            ),
        }

    def read_input_history(
        self,
        agent_id: str,
        sender: str,
        *,
        before_ordinal: int | None = None,
        limit: int,
    ) -> dict[str, Any]:
        """What ``sender`` typed in the Agent's trace, newest first: the composer's input history.

        The whole trace counts, before the last context reset too, and only that User's own inputs.  A
        retracted message gives its version before the retraction, so it can
        be sent again.  ``before_ordinal`` continues from
        an earlier page; ``ordinals`` lists each message's trace position.
        """
        safe_limit = max(1, int(limit))
        if before_ordinal is not None and int(before_ordinal) <= 0:
            raise ValueError("Input page boundary must be positive")
        clean_sender = str(sender or "").strip()
        sequence_id = self._chat_trace(agent_id)
        with self.database.read() as connection:
            rows = chat_rows(
                connection, sequence_id, before=before_ordinal, limit=safe_limit + 1, sender=clean_sender,
            ) if sequence_id and clean_sender else []
            has_more = len(rows) > safe_limit
            selected_rows = _before_retraction(connection, rows[1:] if has_more else rows)
        selected_rows.reverse()
        return {
            "messages": self.messages_from_rows(selected_rows),
            "ordinals": [int(row["ordinal"]) for row in selected_rows],
            "next_before_ordinal": (
                int(selected_rows[-1]["ordinal"]) if has_more and selected_rows else None
            ),
        }

    def chat_message_ordinal(self, agent_id: str, message_id: str) -> int | None:
        """Trace position of one message in the Agent's Chat; None when it is not there."""

        position = self.chat_message_position(agent_id, message_id)
        return position["ordinal"] if position else None

    def chat_message_position(self, agent_id: str, message_id: str) -> dict | None:
        trace = self._chat_trace(agent_id)
        if not trace:
            return None
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT position.ordinal,position_id(position.source_key) AS segment_id FROM sequences s "
                "JOIN chat_message_positions position USING(sequence_key) WHERE s.sequence_id=%s "
                "AND position.message_id=%s AND position.ordinal>s.chat_floor "
                f"AND {SHOWN_KEY_POSITION} ORDER BY position.ordinal DESC LIMIT 1",
                (trace, str(message_id or "").strip()),
            ).fetchone()
        return dict(row) if row else None

    def trace_message_ordinals(self, requests: Sequence[tuple[str, str]]) -> dict[tuple[str, str], int]:
        """Positions of selected messages, including retained history before a reset.

        Only named messages are read. Positions from different Agents are not
        comparable; a relayed conversation uses them within each member only.
        """
        wanted = list(dict.fromkeys(requests))
        if not wanted:
            return {}
        result = {}
        traces = self.chat_traces(list(dict.fromkeys(agent for agent, _ in wanted)))
        with self.database.read() as connection:
            pairs = [(agent, message, traces[agent]) for agent, message in wanted if agent in traces]
            for chunk in in_batches(pairs):
                rows = connection.execute(
                    "SELECT requested.agent_id,requested.message_id,MAX(position.ordinal) AS ordinal "
                    "FROM unnest(%s::text[],%s::text[],%s::text[]) requested(agent_id,message_id,sequence_id) "
                    "JOIN chat_positions position ON position.sequence_id=requested.sequence_id "
                    "AND position.message_id=requested.message_id "
                    f"WHERE {SHOWN_POSITION} GROUP BY requested.agent_id,requested.message_id",
                    tuple(list(column) for column in zip(*chunk)),
                ).fetchall()
                result.update({(str(row["agent_id"]), str(row["message_id"])): int(row["ordinal"]) for row in rows})
        return result

    def admission_member_in(self, connection, agent_id, message_id, *, include_sources=False):
        """Read visibility and freshness together, without switching the caller's schema.

        A lagging projection must go through the locked Chat repair even on a miss.
        A source identity is only a candidate until group ancestry proves ownership.
        """
        prefix = f'"{self.database.schema}".'
        positions = prefix + "chat_message_positions"
        source = prefix + "position_id(position.source_key)"
        candidate = "false"
        parameters = []
        if include_sources:
            candidate = (
                f"EXISTS (SELECT 1 FROM {prefix}segments WHERE {CHAT_PREDICATE} "
                "AND metadata_json#>>'{message,message_id}'=%s)"
            )
            parameters.append(message_id)
        return connection.execute(
            f"SELECT {chat_position_index.BEHIND} AS behind, {candidate} AS possible_source, member.* "
            f"FROM {prefix}agents a JOIN {prefix}sequences s ON s.sequence_key=a.trace_sequence_key "
            f"LEFT JOIN LATERAL (SELECT {source} AS segment_id, "
            f"{_position_metadata(source, prefix=prefix)} AS metadata_json FROM {positions} position "
            "WHERE position.sequence_key=s.sequence_key AND position.message_id=%s "
            f"AND position.ordinal>s.chat_floor AND {_shown_position(positions, 'sequence_key')} "
            "ORDER BY position.ordinal DESC LIMIT 1) member ON TRUE WHERE a.agent_id=%s",
            (*parameters, str(message_id or "").strip() or None, str(agent_id)),
        ).fetchone()

    def chat_message(
        self,
        agent_id: str,
        message_id: str,
    ) -> dict[str, Any] | None:
        """One message of the Agent's Chat; None when it is not there (or was cleared)."""

        trace = self._chat_trace(agent_id)
        with self.database.read() as connection:
            row = _shown_member(connection, trace, message_id)
        return self.messages_from_rows([row])[0] if row is not None else None

    def chat_message_ancestors(self, segment_id: str, message_id: str) -> list[dict[str, Any]]:
        """Immutable input versions used to validate a delivery replay.

        These are provenance records, never extra members of the current Chat.
        """
        with self.database.read() as connection:
            ids = [row["segment_id"] for row in connection.execute("""
                WITH RECURSIVE ancestors(segment_id) AS (
                    SELECT source_segment_id FROM segment_relation_ids WHERE target_segment_id=%s
                    UNION
                    SELECT relation.source_segment_id FROM segment_relation_ids relation
                    JOIN ancestors ON relation.target_segment_id=ancestors.segment_id
                )
                SELECT segment.segment_id FROM ancestors JOIN segments segment USING(segment_id)
                WHERE segment.metadata_json#>>'{message,message_id}'=%s
            """, (segment_id, message_id)).fetchall()]
            return [chat_payload(row["segment_id"], row["metadata"], row["content"])
                    for row in read_segments(connection, ids)]

    def chat_message_provenance(self, agent_id: str, message_id: str) -> dict[str, str]:
        """The current occurrence directly names the Execution that delivered it."""
        trace = self._chat_trace(agent_id)
        with self.database.read() as connection:
            message = _shown_member(connection, trace, message_id)
            if message is None:
                raise KeyError(message_id)
            segment_id = str(message["segment_id"])
            turn = connection.execute(
                f"SELECT execution.provider_session_ref, {PROVIDER_TURN_SQL} AS provider_turn_id "
                "FROM segments segment JOIN executions execution USING(execution_id) WHERE segment.segment_id=%s",
                (segment_id,),
            ).fetchone()
            return {"segment_id": segment_id,
                    "provider_session_ref": str(turn["provider_session_ref"] or "") if turn else "",
                    "provider_turn_id": str(turn["provider_turn_id"] or "") if turn else ""}

    def latest_chat_message(
        self,
        agent_id: str,
        *,
        role: str = "",
    ) -> dict[str, Any] | None:
        """The newest message of the Agent's Chat, of ``role`` when given."""

        wanted = str(role or "").strip().casefold()
        wanted = chat_role(wanted) if wanted else ""
        sequence_id = self._chat_trace(agent_id)
        with self.database.read() as connection:
            if not sequence_id:
                return None
            floor = chat_floor(connection, sequence_id)
            before = None
            while True:
                rows = chat_rows(
                    connection, sequence_id, after=floor, before=before, limit=50 if wanted else 1,
                    user_only=wanted == "user",
                )
                for row in reversed(rows):
                    if not wanted or row["metadata_json"]["message"]["role"] == wanted:
                        return self.messages_from_rows([row])[0]
                if len(rows) < 50:
                    return None
                before = int(rows[0]["ordinal"])

    def trace_chat_messages(self, agent_id: str, message_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        """Messages of the Agent's trace by identity, wherever they stand in it (a clear does not hide them)."""

        return {message: value for (_, message), value in
                self.trace_chat_messages_many([(agent_id, identity) for identity in message_ids]).items()}

    def trace_chat_messages_many(self, requests: Sequence[tuple[str, str]]) -> dict[tuple[str, str], dict[str, Any]]:
        """Selected trace occurrences across holders, with payload projection shared by each batch."""
        found = {}
        for rows in self._selected_trace_batches(requests, _POSITION_ROW):
            for row, message in zip(rows, self.messages_from_rows(rows)):
                found[(row['requested_owner'], message['message_id'])] = message
        return found

    def trace_message_versions(self, requests: Sequence[tuple[str, str]]) -> dict:
        """Identify the selected stored occurrence and the revisions of its body and overlay."""
        fields = """position.message_id, position.source_id, position.occurrence_version AS occurrence,
            CASE WHEN position.source_kind='segment'
                 THEN (SELECT xmin::text FROM segments WHERE segment_id=position.source_id)
                 ELSE (SELECT xmin::text FROM agent_artifacts WHERE operation_id=position.source_id)
            END AS body_version,
            NULL::text AS artifact_version"""
        return {(row['requested_owner'], row['message_id']):
                (row['source_id'], row['occurrence'], row['body_version'], row['artifact_version'])
                for rows in self._selected_trace_batches(requests, fields) for row in rows}

    def _selected_trace_batches(self, requests, fields):
        requested = list(dict.fromkeys((agent, str(message or '').strip()) for agent, message in requests if str(message or '').strip()))
        if not requested:
            return
        traces = self.chat_traces(list(dict.fromkeys(agent for agent, _ in requested)))
        pairs = [(agent, message, traces[agent]) for agent, message in requested if agent in traces]
        for chunk in in_batches(pairs):
            with self.database.read() as connection:
                rows = self.selected_rows_in(connection, chunk, fields)
            yield rows

    @staticmethod
    def selected_rows_in(connection, chunk, fields):
        # Each message's newest shown position.
        return connection.execute(
            f"SELECT DISTINCT ON (requested.agent_id,position.message_id) requested.agent_id AS requested_owner,{fields} "
            "FROM unnest(%s::text[],%s::text[],%s::text[]) requested(agent_id,message_id,sequence_id) "
            "JOIN chat_positions position ON position.sequence_id=requested.sequence_id "
            "AND position.message_id=requested.message_id WHERE TRUE "
            f"AND {SHOWN_POSITION} "
            "ORDER BY requested.agent_id,position.message_id,position.ordinal DESC",
            tuple(list(column) for column in zip(*chunk)),
        ).fetchall()

    def group_source_message(self, agent_id: str, message_id: str) -> dict[str, Any] | None:
        """Read a consumed member for audit/requeue, never as a current Chat entry."""
        return self.group_source_messages(agent_id, [message_id]).get(message_id)

    def group_source_messages(self, agent_id: str, message_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        return {message: value for (_, message), value in
                self.group_source_messages_many([(agent_id, identity) for identity in message_ids]).items()}

    def group_source_messages_many(self, requests: Sequence[tuple[str, str]]) -> dict[tuple[str, str], dict[str, Any]]:
        found = {}
        wanted = list(dict.fromkeys(requests))
        if not wanted:
            return found
        traces = self.chat_traces(list(dict.fromkeys(agent for agent, _ in wanted)))
        with self.database.read() as connection:
            for chunk in in_batches(wanted):
                owners = {}
                for agent, message in chunk:
                    if agent in traces:
                        owners.setdefault((traces[agent], message), []).append(agent)
                rows = group_source_members_for_traces(connection, list(owners))
                contents = message_contents(connection, [row['segment_id'] for row in rows])
                for row in rows:
                    for agent in owners.get((row['trace_sequence_id'], row['member_id']), []):
                        found[(agent, row['member_id'])] = chat_payload(row['segment_id'], row['metadata_json'], contents[row['segment_id']])
        return found

    def message_groups(self, agent_id: str, message_ids: Sequence[str]) -> dict[str, str]:
        """Recover the latest grouping in this trace, including consumed members."""
        with self.database.read() as connection:
            rows = group_source_members(connection, trace_id(connection, agent_id), message_ids)
        return {str(row["member_id"]): str(row["group_id"]) for row in rows}
