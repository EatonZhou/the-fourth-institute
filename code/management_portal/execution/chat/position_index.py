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

Every write that changes a trace keeps both in its own transaction and records
the projected trace revision on its Sequence row. A trace whose
mark is behind (a writer that did not keep the projection, or a rewrite of
the Sequence rows) is rebuilt from the locked trace before it is read
(``lagging`` and ``bring_current``) and when it is written to next.
"""
from __future__ import annotations

from typing import Any, Sequence

from ..agent_data.sequence_storage import member_positions_sql
from . import placement_storage, transform_index
from ..conversation_projection import TYPED_BY_USER

# A message a Family facade relays to a member keeps its sender, but the
# sender's conversation is with the facade: the copy is not their activity.
RELAYED_COPY_PATTERN = r"^(resident_[0-9a-f]{12})/message/(msg_[0-9a-f]{16,64})$"
POSITION_COLUMNS = (
    "sequence_id", "source_kind", "source_id", "ordinal", "segment_type", "message_id",
    "message_kind", "created_at", "actor_ref", "business_ref", "recipient_users",
    "reply_to", "reply_candidate", *placement_storage.FACT_COLUMNS,
)
ACTIVITY_COLUMNS = ("sequence_key", "actor", "latest_at")
TABLE_SQL = """
CREATE TABLE chat_message_positions (
    sequence_key BIGINT NOT NULL REFERENCES sequences(sequence_key),
    source_kind TEXT NOT NULL CHECK (source_kind IN ('segment', 'notice')),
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
    """ + ", ".join(f"{k} {v}" for k,v in (placement_storage.FACT_COLUMNS | placement_storage.RESULT_COLUMNS).items()) + """,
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
        "ON chat_message_positions(message_id) WHERE message_id IS NOT NULL"
    ),
    "chat_message_positions_input_idx": (
        "ON chat_message_positions(sequence_key, ordinal DESC) WHERE segment_type='input'"
    ),
    # The messages naming an actor among given traces.
    "chat_message_positions_recipient_idx": (
        "ON chat_message_positions USING gin(recipient_users) "
        "WHERE segment_type='model'"
    ),
    # The messages answering given inputs within a trace.
    "chat_message_positions_reply_idx": (
        "ON chat_message_positions(sequence_key, reply_to) WHERE reply_to IS NOT NULL"
    ),
    **placement_storage.INDEXES,
    "chat_actor_activity_actor_idx": "ON chat_actor_activity(actor, latest_at DESC, sequence_key)",
}
POSITION_VIEW = """
CREATE VIEW chat_positions AS
SELECT s.sequence_id, p.source_kind, position_id(p.source_key) AS source_id, p.ordinal,
       p.segment_type,p.message_id,p.message_kind,p.created_at,p.actor_ref,p.business_ref,
       p.recipient_users,p.reply_to,p.reply_candidate,p.source_key,p.xmin::text AS occurrence_version,
       """ + ", ".join("p." + col for col in (*placement_storage.FACT_COLUMNS, *placement_storage.RESULT_COLUMNS)) + """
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


SEQUENCE_DDL = """
ALTER TABLE sequences ADD COLUMN chat_floor bigint NOT NULL DEFAULT 0,
    ADD COLUMN chat_revision bigint NOT NULL DEFAULT 0,
    ADD COLUMN projected_chat_revision bigint NOT NULL DEFAULT 0;
CREATE FUNCTION advance_chat_revision() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.chat_revision := OLD.chat_revision + 1;
    RETURN NEW;
END $$;
CREATE TRIGGER advance_chat_revision BEFORE UPDATE OF updated_at,updated_by_actor_ref ON sequences
FOR EACH ROW EXECUTE FUNCTION advance_chat_revision();
"""
BEHIND = "projected_chat_revision <> chat_revision"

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
    "WHERE position.sequence_key=sequence_key_of(%s) AND position.created_at IS NOT NULL "
    "AND position.ordinal > (SELECT chat_floor FROM sequences WHERE sequence_id=%s)"
)
_ACTIVITY_GROUP = " GROUP BY position.sequence_key, contribution.actor"

COLUMNS = "(" + ",".join(STORAGE_COLUMNS) + ")"
UPDATE_COLUMNS = ",".join(f"{column}=EXCLUDED.{column}" for column in POSITION_COLUMNS[3:])


def _changed(table: str, columns: Sequence[str]) -> str:
    return (" WHERE ROW(" + ",".join(f"{table}.{column}" for column in columns)
            + ") IS DISTINCT FROM ROW(" + ",".join(f"EXCLUDED.{column}" for column in columns) + ")")


def _replace_projection(connection: Any, table: str, columns: Sequence[str], key_size: int,
                        desired: str, parameters: tuple, sequence_id: str) -> None:
    """Reconcile a locked trace against one materialized canonical projection.

    Deletion and upsert keys are disjoint. Both consume the same statement
    snapshot, and remain inside the caller's trace-write transaction.
    """
    selector = columns[0] + ("=sequence_key_of(%s)" if columns[0] == "sequence_key" else "=%s")
    keys = columns[:key_size]
    values = columns[key_size:]
    connection.execute(
        "WITH desired(" + ",".join(columns) + ") AS MATERIALIZED (" + desired + "), "
        "removed AS (DELETE FROM " + table + " AS stored WHERE stored." + selector + " "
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
    connection.executescript(SEQUENCE_DDL + TABLE_SQL + placement_storage.DDL + transform_index.TABLE + transform_index.TRIGGER
                             + transform_index.BACKFILL_FUNCTION)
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


def _primary(metadata: str, segment_type: str, sequence_id: str) -> str:
    reservation = placement_storage.primary_execution(f"{metadata}#>>'{{message,message_id}}'", f"sequence_key_of({sequence_id})")
    return f"CASE WHEN {segment_type}='input' THEN {reservation} END"


SEGMENT_COLUMNS = (
    "SELECT member.sequence_id,'segment',segment.segment_id,member.ordinal,segment.segment_type,"
    "parsed.metadata #>> '{message,message_id}',COALESCE(parsed.metadata ->> 'kind',''),"
    "COALESCE(NULLIF(parsed.metadata#>>'{message,created_at}','')::timestamptz,segment.finished_at,segment.started_at),segment.created_by_actor_ref,parsed.metadata #>> '{message,business_ref}',"
    + _recipient_users("parsed.metadata #> '{message,recipients}'") + ","
    + _reply_facts("parsed.metadata")
    + ",segment.created_by_agent_id,NULLIF(segment.execution_id,''),"
    + "COALESCE(parsed.metadata->>'kind'='appended_provider_input' AND "
    + TYPED_BY_USER.format(metadata='parsed.metadata') + ",false),segment.segment_type='model',"
    + _primary("parsed.metadata","segment.segment_type","member.sequence_id")
)


def segment_rows(*, selected: bool) -> str:
    members = (
        f"FROM segments segment CROSS JOIN LATERAL {member_positions_sql('segment.segment_key')} member "
        if selected else "FROM sequence_segments member JOIN segments segment USING(segment_id) "
    )
    return (SEGMENT_COLUMNS + " " + members
            + "CROSS JOIN LATERAL (SELECT segment.metadata_json AS metadata) parsed "
              "WHERE member.sequence_id=%s AND jsonb_typeof(segment.metadata_json -> 'message')='object'"
            + (" AND segment.segment_id=ANY(%s)" if selected else ""))


SEGMENT_ROWS = segment_rows(selected=False)
NOTICE_ROWS = (
    "SELECT position.sequence_id,'notice',operation.operation_id,position.ordinal,"
    "COALESCE(operation.segment_type,''),operation.metadata #>> '{message,message_id}',"
    "COALESCE(operation.metadata ->> 'kind',''),operation.created_at,"
    "operation.created_by_actor_ref,operation.metadata #>> '{message,business_ref}',"
    + _recipient_users("operation.metadata #> '{message,recipients}'") + ","
    + _reply_facts("operation.metadata")
    + ",operation.agent_id,NULLIF(operation.execution_id,''),false,"
    + "coalesce(operation.metadata#>'{message,parts}' @> '[{\"type\":\"subagent_run\"}]'::jsonb OR "
    + "operation.metadata#>'{message,parts}' @> '[{\"type\":\"async_questions\"}]'::jsonb,false),NULL::text"
    + " FROM positioned_operations position JOIN agent_artifacts operation USING(operation_id) "
    "WHERE position.sequence_id=%s AND position.source_kind='notice' AND operation.kind='notice' "
    "AND jsonb_typeof(operation.metadata->'message')='object'"
)


def current(connection: Any, sequence_id: str) -> bool:
    row = connection.execute(
        f"SELECT {BEHIND} AS behind FROM sequences WHERE sequence_id=%s", (sequence_id,),
    ).fetchone()
    return bool(row) and not row["behind"]


def lagging(connection: Any, sequence_ids: Sequence[str] | None = None) -> list[str]:
    where = "" if sequence_ids is None else " AND sequence_id=ANY(%s)"
    rows = connection.execute(
        f"SELECT sequence_id FROM sequences JOIN agents ON trace_sequence_key=sequence_key WHERE {BEHIND}" + where,
        () if sequence_ids is None else (list(sequence_ids),),
    ).fetchall()
    return [row["sequence_id"] for row in rows]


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


def _place_changed(connection: Any, sequence_id: str, rows: Sequence, removed: Sequence = ()) -> None:
    changed = [*rows, *removed]
    if not changed:
        return
    ordinals = [r["ordinal"] for r in changed]
    # An ordinary replacement only affects its own occurrence. Changing an
    # input which delimits a reply block can also move subsequent outputs.
    anchor_fields = ("ordinal", "message_id", "work_execution", "primary_execution", "typed_append", "author_agent")
    def anchors(items):
        return {tuple(r[key] for key in anchor_fields) for r in items if r["typed_append"] or r["primary_execution"]}
    until = max(ordinals) if anchors(rows) == anchors(removed) else None
    receipts = [r["reply_to"] for r in changed if r["segment_type"] == "harness" and r["reply_to"]]
    connection.execute(
        "SELECT project_chat_placement(sequence_key_of(%s),%s,%s,%s)",
        (sequence_id, min(ordinals), receipts, until),
    )


_PLACEMENT_FACTS = "ordinal,segment_type,reply_to,message_id,work_execution,primary_execution,typed_append,author_agent"


def upsert_segments(connection: Any, sequence_id: str, segment_ids: Sequence[str], *, removed=()) -> None:
    if not segment_ids:
        return
    rows = connection.execute(
        f"INSERT INTO chat_message_positions {COLUMNS} {storage_rows(segment_rows(selected=True))} "
        f"ON CONFLICT (sequence_key,source_kind,source_key) DO UPDATE SET {UPDATE_COLUMNS}"
        + _changed("chat_message_positions", POSITION_COLUMNS[3:]) + " RETURNING " + _PLACEMENT_FACTS,
        (sequence_id, list(segment_ids)),
    ).fetchall()
    _place_changed(connection, sequence_id, rows, removed)
    _add_activity(connection, sequence_id, "segment", segment_ids)


def upsert_notices(connection: Any, sequence_id: str, operation_ids: Sequence[str]) -> None:
    if not operation_ids:
        return
    rows = connection.execute(
        f"INSERT INTO chat_message_positions {COLUMNS} {storage_rows(NOTICE_ROWS + ' AND position.operation_id=ANY(%s)')} "
        f"ON CONFLICT (sequence_key,source_kind,source_key) DO UPDATE SET {UPDATE_COLUMNS}"
        + _changed("chat_message_positions", POSITION_COLUMNS[3:]) + " RETURNING " + _PLACEMENT_FACTS,
        (sequence_id, list(operation_ids)),
    ).fetchall()
    _place_changed(connection, sequence_id, rows)
    _add_activity(connection, sequence_id, "notice", operation_ids)


def replace_segments(connection: Any, sequence_id: str, sources: Sequence[str], target: str) -> None:
    """A transformation preserves the first consumed ordinal and all unrelated occurrences."""
    removed = connection.execute(
        "DELETE FROM chat_message_positions WHERE sequence_key=sequence_key_of(%s) AND source_kind='segment' "
        "AND source_key=ANY(ARRAY(SELECT position_key(id) FROM unnest(%s::text[]) ids(id))) "
        "RETURNING actor_ref,recipient_users,created_at," + _PLACEMENT_FACTS,
        (sequence_id, list(sources)),
    ).fetchall()
    upsert_segments(connection, sequence_id, [target], removed=removed)
    last_removed = {}
    for row in removed:
        actors = row["recipient_users"] or [] if row["segment_type"] == "model" else []
        if row["segment_type"] == "input" and row["actor_ref"]:
            actors = [row["actor_ref"].lower()]
        for actor in actors:
            if row["created_at"] and (actor not in last_removed or row["created_at"] > last_removed[actor]):
                last_removed[actor] = row["created_at"]
    if not last_removed:
        return
    actors = [r["actor"] for r in connection.execute(
        "SELECT a.actor FROM chat_actor_activity a JOIN unnest(%s::text[],%s::timestamptz[]) "
        "removed(actor,latest_at) USING(actor) WHERE a.sequence_key=sequence_key_of(%s) "
        "AND a.latest_at<=removed.latest_at",
        (list(last_removed), list(last_removed.values()), sequence_id),
    ).fetchall()]
    if actors:
        # Only the people whose previous maximum was removed can move backwards.
        connection.execute(
            "WITH desired AS MATERIALIZED (" + _ACTIVITY_ROWS
            + " AND contribution.actor=ANY(%s)" + _ACTIVITY_GROUP + "), "
            "removed AS (DELETE FROM chat_actor_activity a WHERE sequence_key=sequence_key_of(%s) "
            "AND a.actor=ANY(%s) AND NOT EXISTS (SELECT FROM desired d WHERE d.actor=a.actor)) "
            "INSERT INTO chat_actor_activity SELECT * FROM desired ON CONFLICT (sequence_key,actor) "
            "DO UPDATE SET latest_at=excluded.latest_at WHERE chat_actor_activity.latest_at<>excluded.latest_at",
            (RELAYED_COPY_PATTERN, sequence_id, sequence_id, list(actors), sequence_id, list(actors)),
        )


def refresh_sequence(connection: Any, sequence_id: str) -> None:
    """Reconcile a locked trace after edits or lag; physically write only changed rows."""
    _replace_projection(
        connection, "chat_message_positions", STORAGE_COLUMNS, 3,
        storage_rows(SEGMENT_ROWS + " UNION ALL " + NOTICE_ROWS), (sequence_id, sequence_id), sequence_id,
    )
    connection.execute(
        "UPDATE sequences s SET projected_chat_revision=chat_revision, chat_floor=f.ordinal "
        "FROM (SELECT coalesce(max(p.ordinal),0) AS ordinal FROM operation_positions p "
        "JOIN agent_operations o USING(operation_id) WHERE p.sequence_key=sequence_key_of(%s) "
        "AND o.kind='context_reset') f WHERE s.sequence_id=%s AND "
        "(s.projected_chat_revision,s.chat_floor) IS DISTINCT FROM (s.chat_revision,f.ordinal)",
        (sequence_id, sequence_id),
    )
    connection.execute("SELECT project_chat_placement(sequence_key_of(%s),0,ARRAY[]::text[])", (sequence_id,))
    refresh_activity(connection, sequence_id)
