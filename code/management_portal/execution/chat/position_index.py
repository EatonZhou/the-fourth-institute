"""The message projection of Agent traces, which every Chat read uses.

Each row of ``chat_message_positions`` places one communication message or
operational notice of a trace: its position, Segment type, message identity
and kind, and the facts reads need without parsing Segment JSON: when and by
whom it was written, the business reference that marks a relayed copy, the
users it names as recipients, the input it answers and whether it can answer
one at all.

``chat_actor_activity`` keeps, for each trace and person, when they last
wrote there or were written to since the trace's last context reset: the
Mailbox orders conversations by it without grouping all of a person's
messages on every read.

Every write that changes a trace keeps both in its own transaction and marks
the trace with the version (MVCC xmin) of its Sequence row. A trace whose
mark is behind (a writer that did not keep the projection, or a rewrite of
the Sequence rows) is rebuilt from the locked trace before it is read
(``lagging`` and ``bring_current``) and when it is written to next.
"""
from __future__ import annotations

from typing import Any, Sequence

# A message a Family facade relays to a member keeps its sender, but the
# sender's conversation is with the facade: the copy is not their activity.
RELAYED_COPY_PATTERN = r"^(resident_[0-9a-f]{12})/message/(msg_[0-9a-f]{16,64})$"
POSITION_COLUMNS = (
    "sequence_id", "source_kind", "source_id", "ordinal", "segment_type", "message_id",
    "message_kind", "created_at", "actor_ref", "business_ref", "recipient_users",
    "reply_to", "reply_candidate",
)
ACTIVITY_COLUMNS = ("sequence_key", "actor", "latest_at")
TABLE_SQL = """
CREATE TABLE chat_message_positions (
    sequence_key BIGINT NOT NULL REFERENCES sequences(sequence_key),
    source_kind TEXT NOT NULL CHECK (source_kind IN ('segment', 'notice', 'sync')),
    source_key BYTEA NOT NULL,
    ordinal BIGINT NOT NULL,
    segment_type TEXT NOT NULL,
    message_id TEXT,
    message_kind TEXT NOT NULL,
    created_at TIMESTAMPTZ,
    actor_ref TEXT,
    business_ref TEXT,
    recipient_users TEXT[],
    reply_to TEXT,
    reply_candidate BOOLEAN,
    PRIMARY KEY (sequence_key, source_kind, source_key)
);
ALTER TABLE chat_message_positions ALTER COLUMN message_id SET (n_distinct = -0.65);
CREATE TABLE chat_actor_activity (
    sequence_key BIGINT NOT NULL REFERENCES sequences(sequence_key),
    actor TEXT NOT NULL,
    latest_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (sequence_key, actor)
);
"""
INDEX_SQL = {
    "chat_message_positions_business_ref_idx": (
        "ON chat_message_positions(business_ref) WHERE business_ref IS NOT NULL"
    ),
    "chat_message_positions_page_idx": "ON chat_message_positions(sequence_key, ordinal DESC)",
    "chat_message_positions_message_idx": (
        "ON chat_message_positions(sequence_key, message_id, ordinal) "
        "WHERE source_kind='segment' AND message_id IS NOT NULL"
    ),
    # A message, Segment or notice, by its identity.  Only the identity is a
    # key: a lookup names many messages and traces, and PostgreSQL 16 would
    # descend once for every pair of them.
    "chat_message_positions_identity_idx": (
        "ON chat_message_positions(message_id) WHERE message_id IS NOT NULL AND source_kind<>'sync'"
    ),
    "chat_message_positions_input_idx": (
        "ON chat_message_positions(sequence_key, ordinal DESC) WHERE segment_type='input'"
    ),
    # The messages naming an actor among given traces.
    "chat_message_positions_recipient_idx": (
        "ON chat_message_positions USING gin(recipient_users) "
        "WHERE segment_type='model' AND source_kind<>'sync'"
    ),
    # The messages answering given inputs within a trace.
    "chat_message_positions_reply_idx": (
        "ON chat_message_positions(sequence_key, reply_to) WHERE reply_to IS NOT NULL AND source_kind<>'sync'"
    ),
    # Every trace's version mark in one small scan, for the listing check.
    "chat_message_positions_mark_idx": (
        "ON chat_message_positions(sequence_key, source_key, message_id) WHERE source_kind='sync'"
    ),
    "chat_actor_activity_actor_idx": "ON chat_actor_activity(actor, latest_at DESC, sequence_key)",
}
POSITION_VIEW = """
CREATE VIEW chat_positions AS
SELECT s.sequence_id, p.source_kind, position_id(p.source_key) AS source_id, p.ordinal,
       p.segment_type,p.message_id,p.message_kind,p.created_at,p.actor_ref,p.business_ref,
       p.recipient_users,p.reply_to,p.reply_candidate,p.source_key,p.xmin::text AS occurrence_version
FROM chat_message_positions p JOIN sequences s USING(sequence_key)
"""
STORAGE_COLUMNS = ("sequence_key", "source_kind", "source_key", *POSITION_COLUMNS[3:])


def storage_rows(query: str) -> str:
    """Translate the desired projection once on its way to physical storage."""
    return (
        "SELECT sequence_key_of(w.sequence_id), w.source_kind, position_key(w.source_id), "
        + ", ".join("w." + col for col in POSITION_COLUMNS[3:]) + " FROM (" + query
        + ") w(" + ",".join(POSITION_COLUMNS) + ")"
    )


MARK = "__sync__"
BEHIND = "mark.message_id IS DISTINCT FROM sequence.xmin::text"


def _mark_of_key(sequence_key: str) -> str:
    return (
        "(SELECT mark.message_id FROM chat_message_positions mark "
        f"WHERE mark.sequence_key={sequence_key} AND mark.source_kind='sync' AND mark.source_key=position_key('{MARK}'))"
    )


def behind(trace: str) -> str:
    """Whether the mark of the trace ``trace`` (an SQL expression) is behind its Sequence row.

    Scalar lookups rather than a join: joined with the Agent and Sequence
    rows, one trace's check took 0.2 ms to plan and 0.02 ms to run.
    """
    key = f"sequence_key_of({trace})"
    return (
        f"{_mark_of_key(key)} IS DISTINCT FROM "
        f"(SELECT sequence.xmin::text FROM sequences sequence WHERE sequence.sequence_id={trace})"
    )
# Each message's contribution: its sender for an input that is not a relayed
# copy, each user it names for a model message; after the last context reset.
# The reset floor names the trace as a parameter: tied to the outer row, PG
# ran it once per message (3.2 s for an 11,515-row trace instead of 8 ms).
_ACTIVITY_ROWS = (
    "SELECT position.sequence_key, contribution.actor, MAX(position.created_at) AS latest_at "
    "FROM chat_message_positions position CROSS JOIN LATERAL ("
    " SELECT lower(position.actor_ref) AS actor WHERE position.segment_type='input'"
    "  AND COALESCE(position.actor_ref,'')<>'' AND NOT COALESCE(position.business_ref ~ %s, FALSE)"
    " UNION ALL SELECT recipient FROM unnest(CASE WHEN position.segment_type='model'"
    "  THEN position.recipient_users ELSE '{}'::text[] END) recipient"
    ") contribution "
    "WHERE position.sequence_key=sequence_key_of(%s) AND position.source_kind<>'sync' AND position.created_at IS NOT NULL "
    "AND position.ordinal > COALESCE((SELECT MAX(reset.ordinal) FROM operation_positions reset "
    "JOIN agent_operations operation USING(operation_id) "
    "WHERE reset.sequence_key=sequence_key_of(%s) AND operation.kind='context_reset'), 0)"
)
_ACTIVITY_GROUP = " GROUP BY position.sequence_key, contribution.actor"

COLUMNS = "(" + ",".join(STORAGE_COLUMNS) + ")"
UPDATE_COLUMNS = ",".join(f"{column}=EXCLUDED.{column}" for column in POSITION_COLUMNS[3:])


def _changed(table: str, columns: Sequence[str]) -> str:
    return (" WHERE ROW(" + ",".join(f"{table}.{column}" for column in columns)
            + ") IS DISTINCT FROM ROW(" + ",".join(f"EXCLUDED.{column}" for column in columns) + ")")


def _replace_projection(connection: Any, table: str, columns: Sequence[str], key_size: int,
                        desired: str, parameters: tuple, sequence_id: str, *, scope: str = "") -> None:
    """Reconcile a locked trace against one materialized canonical projection.

    Deletion and upsert keys are disjoint. Both consume the same statement
    snapshot, and remain inside the caller's trace-write transaction.
    """
    selector = columns[0] + ("=sequence_key_of(%s)" if columns[0] == "sequence_key" else "=%s")
    keys = columns[:key_size]
    values = columns[key_size:]
    connection.execute(
        "WITH desired(" + ",".join(columns) + ") AS MATERIALIZED (" + desired + "), "
        "removed AS (DELETE FROM " + table + " AS stored WHERE stored." + selector + " " + scope
        + " AND NOT EXISTS (SELECT 1 FROM desired wanted WHERE "
        + " AND ".join(f"wanted.{key}=stored.{key}" for key in keys) + ") RETURNING 1) "
        "INSERT INTO " + table + " AS stored (" + ",".join(columns) + ") "
        "SELECT * FROM desired WHERE TRUE ON CONFLICT (" + ",".join(keys) + ") DO UPDATE SET "
        + ",".join(f"{column}=EXCLUDED.{column}" for column in values)
        + _changed("stored", values),
        (*parameters, sequence_id),
    )


def create(connection: Any) -> None:
    """Create the projection in a new store."""
    connection.executescript(TABLE_SQL)
    connection.execute(POSITION_VIEW)
    for name, definition in INDEX_SQL.items():
        connection.execute(f"CREATE INDEX {name} {definition}")


def _recipient_users(recipients: str) -> str:
    return (
        "ARRAY(SELECT lower(recipient->>'id') FROM jsonb_array_elements("
        f"CASE WHEN jsonb_typeof({recipients})='array' THEN {recipients} ELSE '[]'::jsonb END"
        ") recipient WHERE recipient->>'kind'='user')"
    )


def _reply_facts(metadata: str) -> str:
    """The input the message answers, and conversation_projection.REPLY_SEGMENT for it."""
    parts = f"{metadata} #> '{{message,parts}}'"
    return (
        f"{metadata} #>> '{{message,reply_to_message_id}}',"
        f"NOT ({metadata} -> 'message' ? 'harness_input') AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements("
        f"CASE WHEN jsonb_typeof({parts})='array' THEN {parts} ELSE '[]'::jsonb END) part "
        "WHERE part->>'type' IN ('native_turn','resource_changes','subagent_run','tool_call','tool_result'))"
    )


SEGMENT_ROWS = (
    "SELECT member.sequence_id,'segment',segment.segment_id,member.ordinal,segment.segment_type,"
    "parsed.metadata #>> '{message,message_id}',COALESCE(parsed.metadata ->> 'kind',''),"
    "COALESCE(NULLIF(parsed.metadata#>>'{message,created_at}','')::timestamptz,segment.finished_at,segment.started_at),segment.created_by_actor_ref,parsed.metadata #>> '{message,business_ref}',"
    + _recipient_users("parsed.metadata #> '{message,recipients}'") + ","
    + _reply_facts("parsed.metadata")
    + " FROM sequence_segments member JOIN segments segment USING(segment_id) "
    "CROSS JOIN LATERAL (SELECT segment.metadata_json AS metadata) parsed "
    "WHERE member.sequence_id=%s AND jsonb_typeof(segment.metadata_json -> 'message')='object'"
)
NOTICE_ROWS = (
    "SELECT position.sequence_id,'notice',operation.operation_id,position.ordinal,"
    "COALESCE(operation.segment_type,''),operation.metadata #>> '{message,message_id}',"
    "COALESCE(operation.metadata ->> 'kind',''),operation.created_at,"
    "operation.created_by_actor_ref,operation.metadata #>> '{message,business_ref}',"
    + _recipient_users("operation.metadata #> '{message,recipients}'") + ","
    + _reply_facts("operation.metadata")
    + " FROM positioned_operations position JOIN agent_artifacts operation USING(operation_id) "
    "WHERE position.sequence_id=%s AND position.source_kind='notice' AND operation.kind='notice' "
    "AND jsonb_typeof(operation.metadata->'message')='object'"
)


def mark(connection: Any, sequence_id: str) -> None:
    """The trace's rows and kept activity are current at its version."""
    connection.execute(
        "INSERT INTO chat_message_positions "
        "(sequence_key,source_kind,source_key,ordinal,segment_type,message_id,message_kind) "
        "SELECT sequence_key,'sync',position_key(%s),0,'',xmin::text,'' FROM sequences WHERE sequence_id=%s "
        "ON CONFLICT (sequence_key,source_kind,source_key) DO UPDATE SET message_id=EXCLUDED.message_id "
        "WHERE chat_message_positions.message_id IS DISTINCT FROM EXCLUDED.message_id",
        (MARK, sequence_id),
    )


def current(connection: Any, sequence_id: str) -> bool:
    row = connection.execute(
        f"SELECT {_mark_of_key('trace.sequence_key')} IS DISTINCT FROM trace.xmin::text AS behind "
        "FROM sequences trace WHERE trace.sequence_id=%s",
        (sequence_id,),
    ).fetchone()
    return bool(row) and not row["behind"]


def lagging(connection: Any, sequence_ids: Sequence[str] | None = None) -> list[str]:
    """The traces among ``sequence_ids`` (every Agent's trace for None) whose mark is behind."""
    if sequence_ids is None:
        # Every mark in one scan of its partial index (chat_message_positions_mark_idx)
        # rather than one primary-key descent per trace: 50 ms for 7,018 traces before, 10 ms after.
        rows = connection.execute(
            "WITH mark AS (SELECT sequence_key, message_id FROM chat_message_positions "
            f"WHERE source_kind='sync' AND source_key=position_key('{MARK}')) "
            "SELECT sequence.sequence_id FROM agents agent "
            "JOIN sequences sequence ON sequence.sequence_key=agent.trace_sequence_key "
            f"LEFT JOIN mark ON mark.sequence_key=sequence.sequence_key WHERE {BEHIND}"
        ).fetchall()
    else:
        requested = list(dict.fromkeys(str(item) for item in sequence_ids if str(item)))
        if not requested:
            return []
        rows = connection.execute(
            "SELECT trace.sequence_id FROM sequences trace WHERE trace.sequence_id=ANY(%s) "
            f"AND {_mark_of_key('trace.sequence_key')} IS DISTINCT FROM trace.xmin::text",
            (requested,),
        ).fetchall()
    return [str(row["sequence_id"]) for row in rows]


def bring_current(connection: Any, sequence_id: str) -> None:
    """Rebuild a trace whose mark is behind, under its row lock; a current trace is left alone."""
    locked = connection.execute(
        "SELECT 1 FROM sequences WHERE sequence_id=%s FOR UPDATE", (sequence_id,),
    ).fetchone()
    if locked is not None and not current(connection, sequence_id):
        refresh_sequence(connection, sequence_id)


def _add_activity(connection: Any, sequence_id: str, source_kind: str, source_ids: Sequence[str]) -> None:
    """Raise the activity of the people these new or changed messages concern."""
    connection.execute(
        "INSERT INTO chat_actor_activity(sequence_key, actor, latest_at) " + _ACTIVITY_ROWS
        + " AND position.source_kind=%s AND position.source_key=ANY(ARRAY(SELECT position_key(id) FROM unnest(%s::text[]) ids(id)))" + _ACTIVITY_GROUP
        + " ON CONFLICT (sequence_key, actor) DO UPDATE SET"
        " latest_at=GREATEST(chat_actor_activity.latest_at, EXCLUDED.latest_at)"
        " WHERE chat_actor_activity.latest_at < EXCLUDED.latest_at",
        (RELAYED_COPY_PATTERN, sequence_id, sequence_id, source_kind, list(source_ids)),
    )


def refresh_activity(connection: Any, sequence_id: str) -> None:
    """Reconcile activity, including timestamps moving backwards or actors disappearing."""
    _replace_projection(
        connection, "chat_actor_activity", ACTIVITY_COLUMNS, 2, _ACTIVITY_ROWS + _ACTIVITY_GROUP,
        (RELAYED_COPY_PATTERN, sequence_id, sequence_id), sequence_id,
    )


def upsert_segments(connection: Any, sequence_id: str, segment_ids: Sequence[str]) -> None:
    if not segment_ids:
        return
    connection.execute(
        f"INSERT INTO chat_message_positions {COLUMNS} {storage_rows(SEGMENT_ROWS + ' AND member.segment_id=ANY(%s)')} "
        f"ON CONFLICT (sequence_key,source_kind,source_key) DO UPDATE SET {UPDATE_COLUMNS}"
        + _changed("chat_message_positions", POSITION_COLUMNS[3:]),
        (sequence_id, list(segment_ids)),
    )
    _add_activity(connection, sequence_id, "segment", segment_ids)


def upsert_notices(connection: Any, sequence_id: str, operation_ids: Sequence[str]) -> None:
    if not operation_ids:
        return
    connection.execute(
        f"INSERT INTO chat_message_positions {COLUMNS} {storage_rows(NOTICE_ROWS + ' AND position.operation_id=ANY(%s)')} "
        f"ON CONFLICT (sequence_key,source_kind,source_key) DO UPDATE SET {UPDATE_COLUMNS}"
        + _changed("chat_message_positions", POSITION_COLUMNS[3:]),
        (sequence_id, list(operation_ids)),
    )
    _add_activity(connection, sequence_id, "notice", operation_ids)


def refresh_sequence(connection: Any, sequence_id: str) -> None:
    """Reconcile a locked trace after edits or lag; physically write only changed rows."""
    _replace_projection(
        connection, "chat_message_positions", STORAGE_COLUMNS, 3,
        storage_rows(SEGMENT_ROWS + " UNION ALL " + NOTICE_ROWS), (sequence_id, sequence_id), sequence_id,
        scope="AND stored.source_kind<>'sync'",
    )
    refresh_activity(connection, sequence_id)
    mark(connection, sequence_id)
