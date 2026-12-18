"""The edits that change which Segments an Agent trace holds and where."""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .data_executions import refresh_final_reply
from management_common.location_records import located_record
from .data_segments import insert_segment
from .record_values import json_document, stable_segment_id, utc_now
from .data_traces import agent_trace, append_locked_segments, ensure_agent_row, insert_trace_member, lock_sequence, locked_trace, place_operation, remove_trace_member, touch_sequence
from .operations import next_position, put_operation
from ..chat import position_index as chat_position_index


def reset_provider_context_in(connection: Any, agent_id: str, *, reset_at: str, actor_ref: str) -> str:
    operation_id = stable_segment_id("provider_context_reset", agent_id, reset_at)
    sequence_id = locked_trace(connection, agent_id, actor_ref)
    if connection.execute("SELECT 1 FROM agent_operations WHERE operation_id=%s", (operation_id,)).fetchone():
        return operation_id
    put_operation(connection, operation_id=operation_id, kind="provider_context_reset", agent_id=agent_id,
                  created_at=reset_at, data={"actor_ref": actor_ref})
    place_operation(connection, sequence_id, operation_id, next_position(connection, sequence_id), actor_ref)
    return operation_id


class TraceEdits:
    """Appends, transformations, moves and context resets of Agent traces."""

    def __init__(self, database: Any) -> None:
        self.database = database

    def append_agent_segments(self, agent_id: str, segment_ids: Iterable[str], *, actor_ref: str) -> None:
        requested = list(segment_ids)
        def write(c: Any) -> None:
            agent = c.execute('SELECT * FROM agent_trace_ids WHERE agent_id = %s', (agent_id,)).fetchone()
            if agent is None:
                agent = ensure_agent_row(c, agent_id, actor_ref=actor_ref)
            sequence_id = agent["trace_sequence_id"]
            if not lock_sequence(c, sequence_id):
                raise KeyError(sequence_id)
            added = append_locked_segments(c, sequence_id, requested, actor_ref)
            messages = [sid for sid, execution in added.items() if execution is not None]
            if not messages:
                return
            # A UI snapshot can arrive before the completed provider event.
            # Replace that projection position, never append the text twice.
            notices = c.execute("""
                SELECT p.operation_id,p.ordinal,s.segment_id,n.execution_id FROM segments s
                CROSS JOIN LATERAL (SELECT operation_id,execution_id FROM agent_artifacts
                    WHERE kind='notice' AND metadata#>>'{message,message_id}'=s.metadata_json#>>'{message,message_id}'
                    OFFSET 0) n
                JOIN operation_positions p ON p.operation_id=n.operation_id
                WHERE s.segment_id=ANY(%s) AND p.sequence_key=(SELECT sequence_key_of(%s)) AND p.source_kind='notice'
                """, (messages, sequence_id)).fetchall()
            for notice in notices:
                c.execute("""UPDATE segments s SET chat_display=n.chat_display FROM agent_artifacts n
                    WHERE s.segment_id=%s AND n.operation_id=%s
                      AND s.chat_display IS NULL AND n.chat_display IS NOT NULL""",
                    (notice["segment_id"], notice["operation_id"]))
                c.execute("DELETE FROM operation_positions WHERE sequence_key=sequence_key_of(%s) AND operation_id=%s", (sequence_id,notice["operation_id"]))
                c.execute("UPDATE sequence_segments SET ordinal=%s WHERE sequence_id=%s AND segment_id=%s", (notice["ordinal"],sequence_id,notice["segment_id"]))
            if notices:
                chat_position_index.refresh_sequence(c, sequence_id)
            executions = {added[sid] for sid in messages if added[sid]}
            executions.update(row["execution_id"] for row in notices if row["execution_id"])
            for execution_id in sorted(executions):
                refresh_final_reply(c, execution_id)
        self.database.write(write)

    def transform_agent_segments(
        self, agent_id: str, source_ids: Sequence[str], *, segment_id: str,
        content: Any, actor_ref: str, operation_id: str, operation_type: str,
        segment_type: str = "input", content_type: str = "text/plain; charset=utf-8",
        metadata: Mapping[str, Any] | None = None, execution_id: str = "",
        created_at: str = "",
    ) -> str:
        """Atomically replace consumed occurrences, retaining immutable ancestry.

        Only this Agent's sequence changes. A Fork already holding a source keeps
        it. Identical text in another occurrence has no bearing on replacement.
        """
        sources = list(dict.fromkeys(source_ids))
        if not sources:
            raise ValueError("A transformation needs source Segment identities")

        def write(connection: Any) -> str:
            sequence_id = locked_trace(connection, agent_id, actor_ref)
            members = connection.execute(
                "SELECT member.ordinal, member.segment_id, "
                "segment.metadata_json#>>'{message,message_id}' AS message_id "
                "FROM sequence_segments member JOIN segments segment USING(segment_id) "
                "WHERE member.sequence_id=%s AND member.segment_id=ANY(%s) ORDER BY member.ordinal",
                (sequence_id, sources),
            ).fetchall()
            if not members:
                replay = connection.execute(
                    "SELECT 1 FROM sequence_segments WHERE sequence_id=%s AND segment_id=%s",
                    (sequence_id, segment_id),
                ).fetchone()
                if replay:
                    return segment_id
                raise ValueError("Transformation sources are outside the current trace")
            if len(members) != len(sources):
                raise ValueError("Transformation must consume all its current sources")
            first = connection.execute(
                "SELECT metadata_json, created_by_actor_ref, execution_id FROM segments WHERE segment_id=%s",
                (members[0]["segment_id"],),
            ).fetchone()
            facts = {**located_record(first["metadata_json"]), **dict(metadata or {})}
            # Message identity is attached to the occurrence, not its old text.
            at = str(created_at or utc_now())
            insert_segment(
                connection, segment_id=segment_id, segment_type=segment_type,
                content=content, content_type=content_type, metadata=facts,
                 started_at=at, finished_at=at,
                status="completed", created_by_actor_ref=first["created_by_actor_ref"],
                performed_by_actor_ref=actor_ref, created_by_agent_id=agent_id,
                execution_id=execution_id or first["execution_id"],
            )
            receipt_id = stable_segment_id("trace-transformation", sequence_id, operation_id, segment_id)
            for member in members:
                # A fork can transform the same edge in a second trace. Keep
                # each observed position under its owning Agent and receipt.
                position = {"trace_id": sequence_id, "recorded_at": at,
                            "execution_id": execution_id or first["execution_id"],
                            "target_ordinal": int(members[0]["ordinal"]),
                            "source": {"ordinal": int(member["ordinal"]), "message_id": member["message_id"] or ""}}
                row = connection.execute(
                    """INSERT INTO segment_relations AS r (
                           relation_type, source_segment_key, target_segment_key, operation_id,
                           operation_type, operation_version, created_at, actor_ref, metadata_json, trace_positions
                       ) VALUES ('transformed_from',segment_key_of(%s),segment_key_of(%s),%s,%s,'1',%s,%s,'{}',%s)
                       ON CONFLICT (relation_type, source_segment_key, target_segment_key, operation_id)
                       DO UPDATE SET trace_positions = jsonb_set(coalesce(r.trace_positions,'{}'), ARRAY[%s],
                           coalesce(r.trace_positions->%s,'{}') || (excluded.trace_positions->%s))
                       WHERE r.operation_type = excluded.operation_type AND
                           (r.trace_positions #> %s IS NULL OR r.trace_positions #> %s = excluded.trace_positions #> %s)
                       RETURNING 1""",
                    (member["segment_id"], segment_id, operation_id, operation_type, at, actor_ref,
                     json_document({agent_id: {receipt_id: position}}), agent_id, agent_id, agent_id,
                     [agent_id, receipt_id], [agent_id, receipt_id], [agent_id, receipt_id]),
                ).fetchone()
                if not row:
                    raise ValueError("Transformation identity refers to different facts")
            # Preserve the first position; gaps are harmless and retain cursors.
            connection.execute(
                "DELETE FROM sequence_segments WHERE sequence_id=%s AND segment_id=ANY(%s)",
                (sequence_id, sources),
            )
            connection.execute(
                "INSERT INTO sequence_segments(sequence_id,ordinal,segment_id) VALUES (%s,%s,%s)",
                (sequence_id, int(members[0]["ordinal"]), segment_id),
            )
            chat_position_index.replace_segments(connection, sequence_id, sources, segment_id)
            touch_sequence(connection, sequence_id, actor_ref)
            return segment_id

        return self.database.write(write)

    def place_in_trace_before(
        self, agent_id: str, segment_id: str, following: Iterable[str], *, actor_ref: str,
    ) -> bool:
        """Move a trace member before the first of ``following`` that precedes it.

        A compaction recorded after the fact goes before the first message it
        kept, where it happened.  Returns whether it moved.
        """

        later = [str(item) for item in following if str(item)]
        clean_agent = str(agent_id or "").strip()
        if not later or not clean_agent:
            return False

        def write(connection: Any) -> bool:
            trace = agent_trace(connection, clean_agent)
            if trace is None:
                return False
            sequence_id = locked_trace(connection, clean_agent, actor_ref)
            current = connection.execute(
                "SELECT ordinal FROM sequence_segments WHERE sequence_id = %s AND segment_id = %s",
                (sequence_id, segment_id),
            ).fetchone()
            first = connection.execute(
                "SELECT MIN(ordinal) AS ordinal FROM sequence_segments WHERE sequence_id = %s AND segment_id = ANY(%s)",
                (sequence_id, later),
            ).fetchone()
            if current is None or first is None or first["ordinal"] is None:
                return False
            if int(first["ordinal"]) > int(current["ordinal"]):
                return False
            # Both membership changes are protected by locked_trace. Project
            # only their final state, so an untouched suffix retains its tuples.
            remove_trace_member(connection, sequence_id, segment_id, update_projection=False)
            insert_trace_member(connection, sequence_id, int(first["ordinal"]), segment_id,
                                update_projection=False)
            touch_sequence(connection, sequence_id, str(actor_ref or ""))
            chat_position_index.refresh_sequence(connection, sequence_id)
            return True

        return self.database.write(write)

    def reset_provider_context(self, agent_id: str, *, reset_at: str, actor_ref: str) -> str:
        """Discard model context at a fresh restart while retaining chat history."""
        return self.database.write(lambda c: reset_provider_context_in(c, agent_id, reset_at=reset_at, actor_ref=actor_ref))

    def record_context_reset(
        self, agent_id: str, *, reset_at: str, actor_ref: str,
        trace_position: int,
    ) -> str:
        """Record a clear action without adding model content to the trace."""
        if not agent_id or not reset_at:
            raise ValueError("A context reset needs its Agent and time")
        operation_id = stable_segment_id("context_reset", agent_id, reset_at)
        def write(connection: Any) -> str:
            sequence_id = locked_trace(connection, agent_id, actor_ref)
            if connection.execute("SELECT 1 FROM agent_operations WHERE operation_id=%s", (operation_id,)).fetchone():
                return operation_id
            # Public cutoffs count content occurrences; operations and
            # many-to-one transformations can leave gaps in ordinals.
            chat_position_index.bring_current(connection, sequence_id)
            end = next_position(connection, sequence_id)
            offset = max(int(trace_position), 0)
            following = None
            if offset < end - 1:
                following = connection.execute(
                    "SELECT ordinal FROM sequence_member_keys WHERE sequence_key=(SELECT sequence_key_of(%s)) "
                    "ORDER BY ordinal OFFSET %s LIMIT 1", (sequence_id, offset),
                ).fetchone()
            position = int(following["ordinal"]) if following else end
            if following:
                # Detach a shared Fork block once. Keep sparse ordinals and move
                # only the suffix outside its old range while making the gap.
                block = connection.execute("SELECT writable_sequence_block(%s) AS block", (sequence_id,)).fetchone()["block"]
                connection.execute("UPDATE sequence_members SET ordinal=ordinal+%s WHERE block_key=%s AND ordinal>=%s",
                                   (end, block, position))
                connection.execute("UPDATE sequence_members SET ordinal=ordinal-%s+1 WHERE block_key=%s AND ordinal>%s",
                                   (end, block, end))
                connection.execute("UPDATE operation_positions SET ordinal=ordinal+1 "
                                   "WHERE sequence_key=sequence_key_of(%s) AND ordinal>=%s", (sequence_id, position))
                # Relative message order and reply anchors are unchanged.
                connection.execute("UPDATE chat_message_positions SET ordinal=ordinal+1 "
                                   "WHERE sequence_key=sequence_key_of(%s) AND ordinal>=%s", (sequence_id, position))
            put_operation(connection, operation_id=operation_id, kind="context_reset", agent_id=agent_id,
                          created_at=reset_at, data={"actor_ref": actor_ref})
            place_operation(connection, sequence_id, operation_id, position, actor_ref)
            floor = connection.execute(
                "UPDATE sequences SET chat_floor=greatest(%s, chat_floor+1) WHERE sequence_id=%s RETURNING chat_floor",
                (position, sequence_id),
            ).fetchone()["chat_floor"]
            if position == end:
                connection.execute("DELETE FROM chat_actor_activity WHERE sequence_key=sequence_key_of(%s)", (sequence_id,))
            elif floor == position:
                chat_position_index.refresh_activity(connection, sequence_id)
            return operation_id
        return self.database.write(write)

    def clear_chat(self, agent_id: str, *, actor_ref: str = "") -> str:
        """End an Agent's Chat here (a deleted Chatroom): a context reset after all it holds."""

        return self.record_context_reset(
            agent_id, reset_at=utc_now(), actor_ref=actor_ref,
            trace_position=2**31 - 1,
        )
