"""Operational facts, independent of model content and its trace.

Operations record Agent events. Artifacts and notices live outside the event table.
Positions locate actions alongside a sequence without making them its members.
"""
from __future__ import annotations

from typing import Any

from management_common.json_columns import json_text, json_value
from management_common.location_records import located_record


TABLE_SQL = """
CREATE TABLE agent_operations (
    operation_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind NOT IN ('artifact','notice','message_artifact')),
    agent_id TEXT NOT NULL,
    session_ref TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL,
    data_json JSONB COMPRESSION lz4 NOT NULL
);
CREATE INDEX agent_operations_session_idx ON agent_operations(session_ref, agent_id, kind);
-- A trace's last context reset (where its Chat starts) among its few resets,
-- not by reading every operation the trace positions.
CREATE INDEX operations_context_reset_idx ON agent_operations(kind, operation_id)
    WHERE kind IN ('context_reset', 'provider_context_reset');
CREATE TABLE operation_positions (
    sequence_key BIGINT NOT NULL REFERENCES sequences(sequence_key),
    operation_id TEXT NOT NULL,
    ordinal BIGINT NOT NULL,
    source_kind text NOT NULL DEFAULT 'event' CHECK (source_kind IN ('event','artifact','notice')),
    event_ref text GENERATED ALWAYS AS (CASE WHEN source_kind='event' THEN operation_id END) STORED REFERENCES agent_operations(operation_id),
    artifact_ref text GENERATED ALWAYS AS (CASE WHEN source_kind<>'event' THEN operation_id END) STORED REFERENCES agent_artifacts(operation_id),
    PRIMARY KEY(sequence_key, operation_id)
);
CREATE INDEX operation_positions_event_ref_idx ON operation_positions(event_ref) WHERE event_ref IS NOT NULL;
CREATE INDEX operation_positions_artifact_ref_idx ON operation_positions(artifact_ref) WHERE artifact_ref IS NOT NULL;
CREATE INDEX operation_positions_order_idx ON operation_positions(sequence_key, ordinal);
-- An operation's positions by the operation, as sequence_segments has for
-- segments: the traces a notice or a context reset is in.
CREATE INDEX operation_positions_operation_idx ON operation_positions(operation_id, sequence_key);
"""


def put_operation(connection: Any, *, operation_id: str, kind: str, agent_id: str,
                  created_at: str, data: dict, session_ref: str = "") -> str:
    encoded = json_text(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    existing = connection.execute("SELECT kind, agent_id, session_ref, data_json FROM agent_operations WHERE operation_id=%s", (operation_id,)).fetchone()
    if existing:
        if existing["kind"] != kind or existing["agent_id"] != agent_id or existing["session_ref"] != session_ref or located_record(existing["data_json"]) != json_value(encoded):
            raise ValueError("Operation identity refers to different facts")
        return operation_id
    connection.execute("INSERT INTO agent_operations VALUES (%s,%s,%s,%s,%s,%s)",
        (operation_id, kind, agent_id, session_ref, created_at, encoded))
    return operation_id


def next_position(connection: Any, sequence_id: str) -> int:
    row = connection.execute(
        "SELECT GREATEST(COALESCE((SELECT MAX(ordinal) FROM sequence_members WHERE block_key=s.tail_key),0), "
        "COALESCE((SELECT MAX(first_ordinal+member_count-1) FROM sequence_prefixes WHERE sequence_key=s.sequence_key),0), "
        "COALESCE((SELECT MAX(ordinal) FROM operation_positions WHERE sequence_key=s.sequence_key),0)) + 1 AS ordinal FROM sequences s WHERE sequence_id=%s",
        (sequence_id,),
    ).fetchone()
    return int(row["ordinal"])
