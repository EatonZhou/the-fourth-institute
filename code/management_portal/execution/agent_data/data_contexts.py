"""What a Provider session and an Agent hold as model context, read from the Agent trace."""
from __future__ import annotations

import hashlib
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Any

from management_common.database.time import iso_time

from .data_chat import ChatReads, chat_member
from .data_executions import ExecutionRecords
from .data_segments import SegmentRecords, read_segments
from .sequence_storage import member_positions_sql
from .record_values import stable_segment_id, utc_now
from .data_traces import PROVIDER_TURN_SQL, agent_trace, insert_trace_member, locked_trace, place_operation, trace_id, trace_rows
from .operations import put_operation
from ..context.turns import context_turn_starts, is_context_turn_input


# The trace mark of what a Provider session's context began with.
CONTEXT_SEED_KIND = "context_seed"
# A reminder of the Harness loop governor that reached a running turn.
HARNESS_CONTROL_KIND = "harness_control"
CONTEXT_EVIDENCE_POSITION_LIMIT = 2000


def _session_trace_owners(connection: Any, session_ref: str, agent_id: str = "") -> Iterator[str]:
    """Agents whose trace may hold a Provider session's work, most likely first.

    The given Agent, then the Agents that recorded the session's work,
    then the Agents whose traces hold it (a session restart's work was
    merged into its Resident's trace; a Fork's trace holds a copy, the
    original holds the most of it and is the older one), then the
    Residents bound to it (a session nothing worked in yet holds only the
    context its Resident's trace marks).  Each is read only when the ones
    before it did not do.
    """

    seen: set[str] = set()

    def fresh(owners: Iterable[str]) -> Iterator[str]:
        for owner in owners:
            if owner and owner not in seen:
                seen.add(owner)
                yield owner

    yield from fresh([str(agent_id or "").strip()])
    yield from fresh(
        str(row["created_by_agent_id"])
        for row in connection.execute(
            "SELECT segment.created_by_agent_id, COUNT(*) AS members FROM executions execution "
            "JOIN segments segment ON segment.execution_id = execution.execution_id "
            "WHERE execution.provider_session_ref = %s AND segment.execution_id <> '' "
            "GROUP BY 1 ORDER BY 2 DESC",
            (session_ref,),
        ).fetchall()
    )
    yield from fresh(
        str(row["agent_id"])
        for row in connection.execute(
            "SELECT agent.agent_id, COUNT(*) AS members, MIN(sequence.created_at) AS created_at "
            "FROM (SELECT segment.segment_key FROM executions execution "
            "JOIN segments segment ON segment.execution_id = execution.execution_id "
            "WHERE execution.provider_session_ref = %s AND segment.execution_id <> '' LIMIT 500) own "
            f"CROSS JOIN LATERAL {member_positions_sql('own.segment_key')} member "
            "JOIN sequences sequence ON sequence.sequence_id = member.sequence_id "
            "JOIN agent_trace_ids agent ON agent.trace_sequence_id = sequence.sequence_id AND agent.sequence_kind = 'agent_trace' "
            "GROUP BY agent.agent_id ORDER BY members DESC, created_at",
            (session_ref,),
        ).fetchall()
    )
    yield from fresh(
        str(row["binding_id"]).split(":", 1)[1]
        for row in connection.execute(
            "SELECT binding_id FROM provider_bindings WHERE provider_session_ref = %s "
            "AND binding_id LIKE 'resident:%%'",
            (session_ref,),
        ).fetchall()
    )


def _session_window(connection: Any, session_ref: str, agent_id: str) -> tuple[str, int, int] | None:
    for owner in _session_trace_owners(connection, session_ref, agent_id):
        sequence_id = trace_id(connection, owner)
        if not sequence_id:
            continue
        window = connection.execute(
            """WITH owner AS MATERIALIZED (
                   SELECT sequence_key,tail_key FROM sequences WHERE sequence_id=%s
               ), blocks AS MATERIALIZED (
                   SELECT tail_key AS block_key,1::bigint AS lo,NULL::bigint AS hi,0::bigint AS delta FROM owner
                   UNION ALL
                   SELECT block_key,block_first,block_first+member_count,first_ordinal-block_first
                   FROM sequence_prefixes JOIN owner USING(sequence_key)
               ), deliveries AS MATERIALIZED (
                   SELECT p.ordinal,s.segment_key FROM owner JOIN operation_positions p USING(sequence_key)
                   JOIN agent_operations o USING(operation_id)
                   LEFT JOIN segments s ON s.segment_id=o.data_json->>'last_segment_id'
                   WHERE o.session_ref=%s AND o.kind='context_received'
               ), candidates AS (
                   SELECT s.segment_key,true AS own FROM executions e JOIN segments s USING(execution_id)
                   WHERE e.provider_session_ref=%s AND s.execution_id<>''
                   UNION ALL SELECT segment_key,false FROM deliveries WHERE segment_key IS NOT NULL
               ), positions AS (
                   SELECT m.ordinal+b.delta AS ordinal,c.own FROM candidates c
                   JOIN sequence_members m USING(segment_key) JOIN blocks b ON b.block_key=m.block_key
                   AND m.ordinal>=b.lo AND (b.hi IS NULL OR m.ordinal<b.hi)
               )
               SELECT least(min(ordinal) FILTER (WHERE own),(SELECT min(ordinal) FROM deliveries)) AS first,
                      max(ordinal) AS last FROM positions""",
            (sequence_id, session_ref, session_ref),
        ).fetchone()
        if window["first"] is not None and window["last"] is not None:
            return sequence_id, int(window["first"]), int(window["last"])
    return None


def session_transcript_turns(
    connection: Any, session_ref: str, *, agent_id: str = "", prompts_only: bool = False,
) -> dict[str, str]:
    """Select transcript members in order, before loading any of their bodies."""
    window = _session_window(connection, session_ref, agent_id)
    if not window:
        return {}
    sequence_id, first, last = window
    # Timeline inputs default to human_prompt only when no source is recorded.
    predicate = """
        AND segment.segment_type <> 'tool'
        AND (segment.metadata_json->>'role' IN ('user','human')
             OR segment.metadata_json->>'source' = 'human_prompt'
             OR (segment.segment_type = 'input' AND coalesce(segment.metadata_json->>'source','') = ''))
    """ if prompts_only else ""
    return {row["segment_id"]: row["provider_turn_id"] or "" for row in connection.execute(
        f"SELECT segment.segment_id, {PROVIDER_TURN_SQL} AS provider_turn_id "
        "FROM sequence_member_keys m JOIN segments segment USING(segment_key) "
        "LEFT JOIN executions execution USING(execution_id) "
        "WHERE m.sequence_key=(SELECT sequence_key_of(%s)) AND m.ordinal BETWEEN %s AND %s "
        f"{predicate} ORDER BY m.ordinal",
        (sequence_id, first, last),
    )}


def session_transcript_ids(connection: Any, session_ref: str, *, agent_id: str = "") -> list[str]:
    return list(session_transcript_turns(connection, session_ref, agent_id=agent_id))


def read_session_context_ids(connection: Any, session_ref: str, *, agent_id: str = "") -> list[str]:
    window = _session_window(connection, session_ref, agent_id)
    if not window:
        return []
    sequence_id, first, last = window
    return [str(row["segment_id"]) for row in _context_rows(connection, sequence_id, first, last + 1)]


def _context_seed_id(session_ref: str, agent_id: str, segment_ids: Sequence[str]) -> str:
    listed = hashlib.sha256("\0".join(str(item) for item in segment_ids).encode("utf-8")).hexdigest()
    return stable_segment_id(CONTEXT_SEED_KIND, session_ref, agent_id, listed)


def mark_context_received(
    connection: Any, agent_id: str, session_ref: str, segment_ids: Sequence[str],
    *, actor_ref: str,
) -> str:
    if not agent_id or not session_ref:
        raise ValueError("Context delivery needs an Agent and Provider session")
    if not segment_ids:
        return ""
    sequence_id = locked_trace(connection, agent_id, actor_ref)
    rows = connection.execute(
        "SELECT segment_id, ordinal FROM sequence_segments WHERE sequence_id=%s AND segment_id=ANY(%s) ORDER BY ordinal",
        (sequence_id, list(segment_ids)),
    ).fetchall()
    present = [str(row["segment_id"]) for row in rows]
    if set(segment_ids).difference(present):
        raise ValueError("Received context is not present in the Agent trace")
    if list(segment_ids) != present:
        raise ValueError("Received context must follow the Agent trace in order without duplicates")
    operation_id = _context_seed_id(session_ref, agent_id, segment_ids)
    put_operation(connection, operation_id=operation_id, kind="context_received", agent_id=agent_id,
        session_ref=session_ref, created_at=utc_now(),
        data={"first_segment_id": str(rows[0]["segment_id"]), "last_segment_id": str(rows[-1]["segment_id"])})
    place_operation(connection, sequence_id, operation_id, int(rows[0]["ordinal"]), actor_ref)
    return operation_id


def read_agent_context(
    connection: Any, agent_id: str, *, before_message_id: str = "", through_message_id: str = "",
    through_turn_id: str = "", provider_session_ref: str = "", for_delivery: bool = False,
    recent_turns: int = 0, require_round_count: bool = False, binding_id: str = "", references_only: bool = False,
    mailbox_pending: bool = False,
) -> dict[str, Any]:
    trace = agent_trace(connection, agent_id)
    if trace is None:
        raise KeyError(f"Agent trace not found: {agent_id}")
    sequence_id = str(trace["sequence_id"])
    first = 1
    before = None
    if provider_session_ref:
        session_owner = connection.execute(
            "SELECT 1 FROM executions WHERE provider_session_ref=%s AND agent_id=%s "
            "UNION ALL SELECT 1 FROM agent_operations WHERE session_ref=%s AND agent_id=%s "
            "AND kind='context_received' LIMIT 1",
            (provider_session_ref, agent_id, provider_session_ref, agent_id),
        ).fetchone()
        # Inherited messages retain their original session provenance. Its
        # delivery receipts belong to the source, not this independent trace.
        window = _session_window(connection, provider_session_ref, agent_id) if (
            session_owner is not None
        ) else None
        if window and window[0] == sequence_id:
            first = max(first, window[1])
            before = window[2] + 1
    if before_message_id:
        member = chat_member(connection, sequence_id, before_message_id)
        if member is not None:
            before = int(member["ordinal"])
        elif not mailbox_pending:
            raise ValueError("Context input boundary is not in the Agent trace")
        # A waiting input follows this snapshot's tail. If it was placed
        # concurrently, its actual ordinal above already excludes it.
    if through_message_id:
        member = chat_member(connection, sequence_id, through_message_id)
        if member is None:
            raise ValueError("Fork cutoff message is not in the Agent trace")
        # The selected input and following responses form a trace interval.
        # A recorded Provider turn can group appended inputs, but old traces
        # remain usable without any Execution or Provider session record.
        targets = trace_rows(connection, sequence_id, first=int(member["ordinal"]), limit=1)
        if not targets:
            # A notice shown after the trace's last segment, such as an empty reply.
            raise ValueError("Fork cutoff message is not in the Agent trace")
        target = targets[0]
        target_turn = str(target["provider_turn_id"] or "")
        # Use the same turn boundary as recent Fork selection. Held-info
        # Segments carry released_with and stay with the carrier's answers;
        # an absent Provider receipt alone still starts a genuine user turn.
        next_ordinal = int(member["ordinal"]) + 1
        before = None
        while True:
            page = trace_rows(connection, sequence_id, first=next_ordinal, limit=256)
            for row in page:
                item = {"segment_type": row["segment_type"], "metadata": row["metadata_json"]}
                if row["segment_type"] == "compaction" or (
                    is_context_turn_input(item)
                    and (not target_turn or str(row["provider_turn_id"] or "") != target_turn)
                ):
                    before = int(row["ordinal"])
                    break
            if before is not None or len(page) < 256:
                break
            next_ordinal = int(page[-1]["ordinal"]) + 1
        reset = connection.execute(
            "SELECT MIN(p.ordinal) AS ordinal FROM positioned_operations p JOIN agent_operations o USING(operation_id) "
            "WHERE p.sequence_id=%s AND p.ordinal>%s AND o.kind IN ('context_reset','provider_context_reset')",
            (sequence_id, member["ordinal"]),
        ).fetchone()
        if reset["ordinal"] is not None:
            before = min(before, int(reset["ordinal"])) if before is not None else int(reset["ordinal"])
    if through_turn_id:
        before = _turn_end(connection, sequence_id, through_turn_id, first, before - 1 if before else None) + 1
    rows = _context_rows(connection, sequence_id, first, before, for_delivery)
    if recent_turns:
        starts = context_turn_starts([
            {**row, "metadata": row["metadata_json"]} for row in rows
        ])
        if require_round_count:
            rows = rows[starts[max(0, len(starts) - recent_turns)]:] if starts else []
        elif len(starts) > recent_turns:
            rows = rows[starts[-recent_turns]:]
    if binding_id and rows:
        binding = connection.execute(
            "SELECT provider_session_ref, provider FROM provider_bindings "
            "JOIN provider_sessions USING(provider_session_ref) WHERE binding_id=%s", (binding_id,),
        ).fetchone()
        if binding:
            rows = _undelivered_rows(connection, sequence_id, agent_id, binding["provider_session_ref"], rows)
            from ..providers.declarations import DECLARATIONS
            provider = DECLARATIONS.get(binding["provider"])
            display_only = provider.display_only_segment_predicate() if provider else None
            if display_only:
                if not references_only:
                    segments = [s for s in _snapshot(connection, rows)["segments"] if not display_only(s)]
                    return {"segments": segments, "empty_context": not segments}
                # Preserve Provider filtering without loading unrelated tool,
                # compaction, or media payloads just to forward their IDs.
                kinds = provider.display_only_segment_types
                candidates = [row for row in rows if not kinds or row["segment_type"] in kinds]
                if candidates:
                    hidden = {s["segment_id"] for s in _snapshot(connection, candidates)["segments"] if display_only(s)}
                    rows = [row for row in rows if row["segment_id"] not in hidden]
    if references_only:
        refs = [{"segment_id": row["segment_id"]} for row in rows]
        if for_delivery:
            for ref, row in zip(refs, rows):
                ref["provider_turn_id"] = str(row["provider_turn_id"] or "")
        return {"segments": refs, "empty_context": not refs}
    return _snapshot(connection, rows)


def _undelivered_rows(connection, sequence_id, agent_id, session_ref, rows):
    # A live session continues after its latest known delivery. Compaction or
    # switching accounts can leave gaps before that point in the Agent trace.
    receipt = connection.execute(
        "SELECT MAX(last.ordinal) AS through_ordinal "
        "FROM positioned_operations position JOIN agent_operations op USING(operation_id) "
        "JOIN sequence_segments last ON last.sequence_id=position.sequence_id "
        "AND last.segment_id=op.data_json->>'last_segment_id' "
        "WHERE position.sequence_id=%s AND op.kind='context_received' "
        "AND op.agent_id=%s AND op.session_ref=%s AND position.ordinal <= %s",
        (sequence_id, agent_id, session_ref, rows[-1]["ordinal"]),
    ).fetchone()
    through = receipt["through_ordinal"]
    held = {row["segment_id"] for row in rows if through is not None and row["ordinal"] <= through}
    held.update(row["segment_id"] for row in rows if row["execution_session"] == session_ref and (
            row["provider_turn_id"] or row["segment_type"] in {"compaction", "model", "tool"}
        ))
    # Held infos travel inside their carrier's prompt, not as separate
    # executions. A release association alone is not delivery: the carrier
    # must itself be known to this session.
    carriers = {}
    for row in rows:
        if row["segment_type"] != "input":
            continue
        message = (row["metadata_json"] or {}).get("message") or {}
        carrier_id = message.get("released_with")
        if carrier_id:
            if carrier_id not in carriers:
                carriers[carrier_id] = chat_member(connection, sequence_id, carrier_id)
            carrier = carriers[carrier_id]
            if carrier is not None and carrier["segment_id"] in held:
                held.add(row["segment_id"])
    for index in range(len(rows) - 1, -1, -1):
        if rows[index]["segment_id"] in held:
            return rows[index + 1:]
    return rows


def _turn_end(connection, sequence_id, turn_id, first, last):
    cutoff = connection.execute(
        "SELECT MAX(m.ordinal) AS ordinal FROM sequence_segments m JOIN segments segment USING(segment_id) "
        "LEFT JOIN executions execution USING(execution_id) WHERE m.sequence_id=%s AND m.ordinal >= %s "
        f"AND (%s::bigint IS NULL OR m.ordinal <= %s) AND {PROVIDER_TURN_SQL}=%s",
        (sequence_id, first, last, last, turn_id),
    ).fetchone()
    if cutoff["ordinal"] is None:
        raise ValueError("Fork cutoff has no recorded context in this Agent trace")
    return int(cutoff["ordinal"])


def _context_rows(connection, sequence_id, first, before, respect_latest_reset=False):
    reset_before = None if respect_latest_reset else before
    boundary = connection.execute(
        "SELECT COALESCE(MAX(p.ordinal),0) AS ordinal FROM positioned_operations p "
        "JOIN agent_operations o USING(operation_id) WHERE p.sequence_id=%s "
        "AND o.kind IN ('context_reset','provider_context_reset') "
        "AND (%s::bigint IS NULL OR p.ordinal < %s)", (sequence_id, reset_before, reset_before),
    ).fetchone()
    first = max(first, int(boundary["ordinal"]) + 1)
    rows = []
    while True:
        page = trace_rows(connection, sequence_id, first=first, before=before,
                          newest_first=True, limit=256)
        stop = False
        for row in page:
            rows.append(row)
            if row["segment_type"] == "compaction":
                stop = True
                break
        if stop or len(page) < 256:
            break
        before = int(page[-1]["ordinal"])
    rows.reverse()
    return rows


def _snapshot(connection, rows):
    segments = read_segments(connection, [str(row["segment_id"]) for row in rows])
    for item, row in zip(segments, rows):
        item["provider_turn_id"] = str(row["provider_turn_id"] or "")
    return {"segments": segments, "empty_context": not segments}


class AgentContexts:
    """Context snapshots, session context heads and the marks of received context."""

    def __init__(self, database: Any, *, segments: SegmentRecords, executions: ExecutionRecords,
                 chat: ChatReads) -> None:
        self.database = database
        self.segments = segments
        self.executions = executions
        self.chat = chat

    def binding_has_context(self, binding_id: str, *, agent_id: str) -> bool:
        """A received prefix or accepted input establishes this Agent's current Session context."""
        with self.database.snapshot() as connection:
            return connection.execute(
                "SELECT 1 FROM provider_bindings b WHERE b.binding_id=%s AND (EXISTS ("
                "SELECT 1 FROM executions e WHERE e.provider_session_ref=b.provider_session_ref AND e.agent_id=%s "
                "AND e.input_accepted IS NOT NULL) OR EXISTS (SELECT 1 FROM agent_operations o WHERE "
                "o.session_ref=b.provider_session_ref AND o.agent_id=%s AND o.kind='context_received'))",
                (binding_id, agent_id, agent_id),
            ).fetchone() is not None

    def agent_context_snapshot(
        self, agent_id: str, *, before_message_id: str = "", through_message_id: str = "",
        through_turn_id: str = "", provider_session_ref: str = "", recent_turns: int = 0,
        require_round_count: bool = False, references_only: bool = False,
    ) -> dict[str, Any]:
        """The Agent's own effective window, including a Fork with no session yet.

        Walk backwards to the last compaction/reset. Read payloads only for the
        retained window. Execution receipts do not determine trace membership.
        Historical cutoffs use the reset boundary applicable at that point.
        """
        if before_message_id or through_message_id:
            # The boundary messages are found by the projection (chat_member).
            self.chat.chat_traces([agent_id])
        with self.database.snapshot() as connection:
            return read_agent_context(
                connection, agent_id, before_message_id=before_message_id, through_message_id=through_message_id,
                through_turn_id=through_turn_id, provider_session_ref=provider_session_ref,
                recent_turns=recent_turns, require_round_count=require_round_count, references_only=references_only,
            )

    def delivery_context_snapshot(
        self, agent_id: str, *, message_id: str, binding_id: str = "",
        mailbox_pending: bool = False, references_only: bool = False,
    ) -> dict[str, Any]:
        """Read contextual input predecessors within the current reset window."""
        if message_id:
            self.chat.chat_traces([agent_id])
        with self.database.snapshot() as connection:
            return read_agent_context(
                connection, agent_id, before_message_id=message_id, for_delivery=True, binding_id=binding_id,
                mailbox_pending=mailbox_pending, references_only=references_only,
            )

    def source_model(self, segment_ids):
        """Identify the execution that supplied the newest model turn in the frozen history."""
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT e.provider,e.model FROM unnest(%s::text[]) WITH ORDINALITY AS r(id,pos) "
                "JOIN segments s ON s.segment_id=r.id JOIN executions e ON e.execution_id=s.execution_id "
                "WHERE s.segment_type IN ('model','compaction','tool') ORDER BY r.pos DESC LIMIT 1",
                (segment_ids,),
            ).fetchone()
        return (row["provider"], row["model"] or "") if row else ("", "")

    def insert_import_checkpoint(self, agent_id, *, source_ids, segment_id, items, serialize,
                                 actor, execution_id):
        """Place the frozen replacement immediately after its last source.

        Keep context outside the imported suffix, including a concurrently
        queued input after the source boundary. The caller records the import
        intent in the same transaction.
        """
        with self.database.transaction() as connection:
            trace = locked_trace(connection, agent_id, actor)
            last = connection.execute(
                "SELECT ordinal FROM sequence_segments WHERE sequence_id=%s AND segment_id=%s",
                (trace, source_ids[-1]),
            ).fetchone()
            if not last:
                raise ValueError("Import source is outside the Agent trace")
            previous = connection.execute(
                "SELECT 1 FROM sequence_segments WHERE sequence_id=%s AND segment_id=%s",
                (trace, segment_id),
            ).fetchone()
            if previous:
                history = self.segments.segment(segment_id)["content"]["replacement_history"]
                if history[-len(items):] != items:
                    raise ValueError("Import checkpoint identity refers to a different wire history")
                return len(history) - len(items)
            position = last["ordinal"] + 1
            rows = _context_rows(connection, trace, 1, position)
            source_set = set(source_ids)
            ordered = [row["segment_id"] for row in rows if row["segment_id"] in source_set]
            if ordered != source_ids:
                raise ValueError("Import source order or context boundary changed")
            start = next(i for i, row in enumerate(rows) if row["segment_id"] == source_ids[0])
            omitted = [row for row in rows[start:] if row["segment_id"] not in source_set]
            if omitted and serialize(_snapshot(connection, omitted)["segments"]):
                raise ValueError("Cannot replace an interleaved Agent history")
            prefix = serialize(_snapshot(connection, rows[:start])["segments"]) if start else []
            self.segments.put_segment(
                segment_id=segment_id, segment_type="compaction", content_type="application/json",
                content={"replacement_history": prefix + items}, created_by_agent_id=agent_id,
                created_by_actor_ref=actor, performed_by_actor_ref="codex", execution_id=execution_id,
                compressed_source_ids=[row["segment_id"] for row in rows],
            )
            insert_trace_member(connection, trace, position, segment_id)
            return len(prefix)

    def context_evidence_snapshot(self, agent_id: str) -> dict[str, Any]:
        """Read audit counts, effective context and bounded import facts atomically.

        This is an explicit diagnostic read. Normal conversation reads do not
        load model context. Its owner must authorize the Agent before calling.
        """
        with self.database.snapshot() as connection:
            observation = connection.execute(
                "SELECT clock_timestamp() AS sampled_at, "
                "current_setting('transaction_isolation') AS isolation, "
                "current_setting('transaction_read_only') AS read_only"
            ).fetchone()
            if observation["isolation"] != "repeatable read" or observation["read_only"] != "on":
                raise RuntimeError("Context evidence requires a read-only repeatable-read snapshot")
            trace = agent_trace(connection, agent_id)
            positions = {"schema": "tfi.trace-position-evidence",
                         "sampled_at": iso_time(observation["sampled_at"]),
                         "consistency": "repeatable_read_read_only",
                         "trace_id": trace["sequence_id"] if trace else "",
                         "trace_updated_at": iso_time(trace["updated_at"]) if trace else "",
                         "entries": [], "truncated": False}
            if trace is None:
                return {"trace_counts": {}, "segments": [], "imports": [], "imports_truncated": False,
                        "trace_positions": positions, "transformations": [], "transformations_truncated": False}
            rows = connection.execute(
                "SELECT member.ordinal, member.segment_id, segment.segment_type, substr(payload.payload_ref,9) AS content_sha256, "
                "segment.execution_id, segment.started_at AS segment_started_at, "
                "segment.finished_at AS segment_finished_at, "
                "segment.metadata_json#>>'{message,message_id}' AS message_id, "
                "segment.metadata_json#>>'{provider_observation,item_id}' AS provider_item_id, "
                f"{PROVIDER_TURN_SQL} AS provider_turn_id, execution.provider_session_ref, "
                "session.provider, session.backend_route_id, session.backend_session_id "
                "FROM sequence_segments member JOIN segments segment USING(segment_id) "
                "JOIN payloads payload ON payload.payload_key=segment.payload_key "
                "LEFT JOIN executions execution ON execution.execution_id=segment.execution_id "
                "LEFT JOIN provider_sessions session USING(provider_session_ref) "
                "WHERE member.sequence_id=%s ORDER BY member.ordinal LIMIT %s",
                (trace["sequence_id"], CONTEXT_EVIDENCE_POSITION_LIMIT + 1),
            ).fetchall()
            positions["entries"] = [
                {key: (int(value) if key == "ordinal" else iso_time(value) if key in
                       {"segment_started_at", "segment_finished_at"} else value or "")
                 for key, value in dict(row).items()} for row in rows[:CONTEXT_EVIDENCE_POSITION_LIMIT]]
            positions["truncated"] = len(rows) > CONTEXT_EVIDENCE_POSITION_LIMIT
            transformations = connection.execute(
                """SELECT receipt.key AS receipt_id, r.operation_id, r.operation_type, r.target_segment_id,
                          receipt.value - 'source' AS position,
                          jsonb_agg((receipt.value->'source') || jsonb_build_object(
                              'segment_id', r.source_segment_id, 'content_sha256', substring(p.payload_ref FROM 9))
                              ORDER BY (receipt.value#>>'{source,ordinal}')::bigint) AS sources
                   FROM segment_relation_ids r JOIN segments s ON s.segment_key=r.source_segment_key
                   JOIN payloads p ON p.payload_key=s.payload_key
                   CROSS JOIN LATERAL jsonb_each(r.trace_positions->%s) receipt
                   WHERE r.trace_positions IS NOT NULL
                     AND jsonb_path_query_array(r.trace_positions, '$.keyvalue().key') ? %s
                   GROUP BY receipt.key, r.operation_id, r.operation_type, r.target_segment_id,
                            receipt.value - 'source'
                   ORDER BY ((receipt.value - 'source')->>'recorded_at')::timestamptz DESC, receipt.key DESC
                   LIMIT %s""",
                (agent_id, agent_id, CONTEXT_EVIDENCE_POSITION_LIMIT + 1),
            ).fetchall()
            counts = connection.execute(
                "SELECT s.segment_type, COUNT(*) AS count FROM sequence_segments m "
                "JOIN segments s USING(segment_id) WHERE m.sequence_id=%s GROUP BY s.segment_type",
                (trace["sequence_id"],),
            ).fetchall()
            context_rows = _context_rows(connection, trace["sequence_id"], 1, None)
            compaction_ids = [item["segment_id"] for item in context_rows
                              if item["segment_type"] == "compaction"]
            compressed_from = [dict(row) for row in connection.execute(
                "SELECT t.segment_id AS target_segment_id,s.segment_id AS source_segment_id FROM segments t "
                "CROSS JOIN LATERAL unnest(t.compressed_source_keys) src(key) JOIN segments s ON s.segment_key=src.key "
                "WHERE t.segment_id=ANY(%s) ORDER BY t.segment_id,s.segment_id LIMIT 2001", (compaction_ids,),
            ).fetchall()] if compaction_ids else []
            rows = connection.execute(
                "SELECT operation_id,content,metadata FROM agent_artifacts WHERE agent_id=%s "
                "AND kind='artifact' AND starts_with(operation_id, 'segment_fork_import_') "
                "ORDER BY created_at DESC, operation_id DESC LIMIT 21", (agent_id,),
            ).fetchall()
            imports = []
            for row in rows[:20]:
                if (row["metadata"] or {}).get("kind") != "fork_history_delivery":
                    continue
                imports.append({"operation_id": row["operation_id"], "content": row["content"]})
            # The current window and several import receipts can all name
            # the same immutable segments. Only their turn associations vary.
            identities = [row["segment_id"] for row in context_rows]
            identities.extend(str(ref["segment_id"]) for item in imports for ref in item["content"]["segments"])
            identities.extend({item["content"]["checkpoint_segment_id"] for item in imports
                               if item["content"].get("checkpoint_segment_id")})
            segments = {item["segment_id"]: item for item in read_segments(connection, identities)}
            for item in imports:
                checkpoint = item["content"].get("checkpoint_segment_id")
                if checkpoint:
                    item["checkpoint"] = segments[checkpoint]["content"]["replacement_history"]
                item["segments"] = [
                    {**segments[ref["segment_id"]], "provider_turn_id": str(ref.get("provider_turn_id") or "")}
                    for ref in item["content"]["segments"]
                ]
            return {"trace_counts": {row["segment_type"]: int(row["count"]) for row in counts},
                    "segments": [{**segments[row["segment_id"]], "provider_turn_id": str(row["provider_turn_id"] or "")}
                                 for row in context_rows], "imports": imports,
                    "compressed_from": compressed_from[:2000],
                    "compressed_from_truncated": len(compressed_from) > 2000,
                    "trace_positions": positions,
                    "transformations": [{"schema": "tfi.trace-transformation", "receipt_id": row["receipt_id"],
                                         "operation_id": row["operation_id"], "operation_type": row["operation_type"],
                                         "target_segment_id": row["target_segment_id"], "sources": row["sources"],
                                         **row["position"]}
                                        for row in transformations[:CONTEXT_EVIDENCE_POSITION_LIMIT]],
                    "transformations_truncated": len(transformations) > CONTEXT_EVIDENCE_POSITION_LIMIT,
                    "imports_truncated": len(rows) > 20}

    def latest_context_compaction(self, agent_id: str, *, since: str = "") -> dict[str, Any] | None:
        """The compaction that heads an agent's newest Provider context.

        The newest context is that of the Provider session of the agent's most
        recent Execution (after ``since``, as for ``latest_provider_session_ref``),
        read from the trace.  Returns that compaction Segment, or ``None`` when
        the context has not been compacted.
        """

        provider_session_ref = self.executions.latest_provider_session_ref(agent_id, since=since)
        if not provider_session_ref:
            return None
        return self.session_context_head(provider_session_ref, agent_id=agent_id)

    def message_in_context(self, agent_id: str, message_id: str, *, since: str = "") -> bool:
        """Whether a Chat message the Provider took is still in the agent's newest context.

        The newest context is the one ``latest_context_compaction`` reads: the
        Provider session of the agent's most recent Execution after ``since``,
        from its last compaction on.  A message no Provider took, one a clear
        hid, one an earlier session took and one a compaction has since
        summarised are not in it.
        """

        try:
            source = self.chat.chat_message_provenance(agent_id, message_id)
        except KeyError:
            return False
        # A fresh restart clears the canonical context before the next lazy
        # Provider session exists. The latest execution still names the old
        # session in that interval, so its context window alone is stale.
        with self.database.read() as connection:
            trace = agent_trace(connection, agent_id)
            if trace is None:
                return False
            reset = connection.execute(
                "SELECT 1 FROM sequence_segments member JOIN positioned_operations boundary "
                "ON boundary.sequence_id=member.sequence_id AND boundary.ordinal>member.ordinal "
                "JOIN agent_operations operation USING(operation_id) "
                "WHERE member.sequence_id=%s AND member.segment_id=%s "
                "AND operation.kind IN ('context_reset','provider_context_reset') LIMIT 1",
                (trace["sequence_id"], source["segment_id"]),
            ).fetchone()
            if reset is not None:
                return False
        provider_session_ref = self.executions.latest_provider_session_ref(agent_id, since=since)
        if not provider_session_ref or source["provider_session_ref"] != provider_session_ref:
            return False
        return source["segment_id"] in self.session_context_ids(provider_session_ref, agent_id=agent_id)

    def session_context_head(self, provider_session_ref: str, *, agent_id: str = "") -> dict[str, Any] | None:
        """The compaction at the head of this Provider session, if any."""
        context = self.session_context_ids(provider_session_ref, agent_id=agent_id)
        members = self.segments.segment_members(context[:1])
        if members and members[0]["segment_type"] == "compaction":
            return self.segments.segment(members[0]["segment_id"])
        return None

    def session_context_ids(self, provider_session_ref: str, *, agent_id: str = "") -> list[str]:
        """A Provider session's current context as read from its Agent trace."""

        with self.database.read() as connection:
            return read_session_context_ids(
                connection, str(provider_session_ref or ""), agent_id=agent_id,
            )

    def execution_compaction(self, agent_id: str, execution_id: str) -> str:
        """Recover only a compaction committed by this execution in its own trace."""
        with self.database.read() as connection:
            row = connection.execute(
                """SELECT s.segment_id FROM segments s
                   JOIN executions e USING(execution_id)
                   JOIN agents a ON a.agent_id=e.agent_id
                   JOIN sequence_member_keys m ON m.sequence_key=a.trace_sequence_key AND m.segment_key=s.segment_key
                   WHERE s.execution_id=%s AND s.execution_id<>'' AND s.segment_type='compaction'
                     AND e.agent_id=%s AND s.created_by_agent_id=e.agent_id
                     AND s.metadata_json->>'source'='provider_compaction'
                   ORDER BY m.ordinal DESC LIMIT 1""", (execution_id, agent_id),
            ).fetchone()
            return row["segment_id"] if row else ""

    def session_compaction(
        self, provider_session_ref: str, provider_compaction_ref: str, *, agent_id: str = "",
    ) -> str:
        """The compaction recorded for a session under the Provider's own identity, if any.

        Recorded by one of the session's Executions, or (recorded by a
        backfill) held in the session's transcript.
        """

        session_ref = str(provider_session_ref or "")
        reference = str(provider_compaction_ref or "")
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT segment.segment_id FROM executions execution "
                "JOIN segments segment ON segment.execution_id = execution.execution_id "
                # segments_execution_idx covers only Segments of an Execution.
                "WHERE execution.provider_session_ref = %s AND segment.execution_id <> '' "
                "AND segment.segment_type = 'compaction' "
                "AND segment.metadata_json ->> 'provider_compaction_ref' = %s LIMIT 1",
                (session_ref, reference),
            ).fetchone()
            if row is not None:
                return str(row["segment_id"])
            window = _session_window(connection, session_ref, agent_id)
            if not window:
                return ""
            row = connection.execute(
                "SELECT s.segment_id FROM sequence_member_keys m JOIN segments s USING(segment_key) "
                "WHERE m.sequence_key=(SELECT sequence_key_of(%s)) AND m.ordinal BETWEEN %s AND %s "
                "AND s.segment_type='compaction' AND s.metadata_json->>'provider_compaction_ref'=%s "
                "ORDER BY m.ordinal LIMIT 1", (*window, reference),
            ).fetchone()
            return row["segment_id"] if row else ""

    def record_context_received(
        self,
        agent_id: str,
        provider_session_ref: str,
        segment_ids: Sequence[str],
        *,
        actor_ref: str,
    ) -> str:
        """Record a context_received operation at the inherited trace members.

        The selected Segments must already belong to this Agent's trace.
        The operation records their delivery to the Provider session without
        inserting or reordering content. Repeated delivery is idempotent.
        """

        def write(connection: Any) -> str:
            return mark_context_received(
                connection, str(agent_id), str(provider_session_ref), segment_ids,
                actor_ref=actor_ref,
            )

        return self.database.write(write)

    def provider_context_snapshot(
        self,
        *,
        provider: str = "",
        backend_session_id: str = "",
        backend_route_id: str = "",
        provider_session_ref: str = "",
        through_turn_id: str = "",
        agent_id: str = "",
        context_cleared: bool = False,
    ) -> dict[str, Any] | None:
        """Freeze model context, not the audit transcript, in one read snapshot.

        A historical cutoff is resolved in what the session held, read from
        the Agent trace within the session’s ordinal range, before applying its
        last compaction there. A later compaction must never leak future
        facts into a Fork-from-here snapshot.  An agent without a session is
        empty when it never ran, or when its context was cleared
        (``context_cleared``): the audit trace then holds only cleared work.
        """
        with self.database.snapshot() as connection:
            exact_session_ref = str(provider_session_ref or "").strip()
            if exact_session_ref:
                session = connection.execute(
                    'SELECT * FROM provider_sessions WHERE provider_session_ref=%s',
                    (exact_session_ref,),
                ).fetchone()
            else:
                session = connection.execute(
                    'SELECT * FROM provider_sessions WHERE provider=%s AND backend_route_id=%s AND backend_session_id=%s',
                    (provider, backend_route_id, backend_session_id),
                ).fetchone()
            if session is None:
                if context_cleared:
                    return {"segments": [], "empty_context": True}
                if agent_id and not (backend_session_id or provider_session_ref or through_turn_id):
                    return read_agent_context(connection, agent_id)
                return None
            window = _session_window(connection, str(session["provider_session_ref"]), agent_id)
            if not window:
                if through_turn_id:
                    raise ValueError("Fork cutoff has no recorded Provider context")
                return {"segments": [], "empty_context": True}
            sequence_id, first, last = window
            if through_turn_id:
                last = _turn_end(connection, sequence_id, through_turn_id, first, last)
            snapshot = _snapshot(connection, _context_rows(connection, sequence_id, first, last + 1))
            return {
                "provider_session_ref": str(session["provider_session_ref"]),
                "provider": str(session["provider"]),
                "backend_session_id": str(session["backend_session_id"]),
                "backend_route_id": str(session["backend_route_id"]),
                "through_turn_id": through_turn_id,
                **snapshot,
            }

    def fork_context_segments(self, references: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        ids = [str(item["segment_id"]) for item in references]
        with self.database.read() as connection:
            segments = read_segments(connection, ids)
            if [item["segment_id"] for item in segments] != ids:
                raise ValueError("Fork context snapshot is incomplete")
            for segment, reference in zip(segments, references):
                segment["provider_turn_id"] = str(reference.get("provider_turn_id") or "")
            return segments
