"""Recipient lookup for active Conversation questions, indexed by their closing event."""
from typing import NamedTuple

TABLE = "conversation_question_recipients"


class Recipient(NamedTuple):
    user_id: str
    source_resident_id: str
    source_message_id: str
    resident_id: str
    slot: str
    kind: str
    created_at: str
    execution_id: str
    input_id: str


TABLE_COLUMNS = {TABLE: Recipient._fields}


def create_schema(c):
    c.executescript(f"""
        CREATE TABLE {TABLE} (
            user_id text NOT NULL,
            source_resident_id text NOT NULL REFERENCES residents ON DELETE CASCADE,
            source_message_id text NOT NULL,
            resident_id text NOT NULL REFERENCES residents ON DELETE CASCADE,
            slot text NOT NULL, kind text NOT NULL, created_at timestamptz NOT NULL,
            execution_id text NOT NULL, input_id text NOT NULL,
            PRIMARY KEY (source_resident_id, source_message_id, slot, user_id)
        );
        CREATE INDEX ON {TABLE}(user_id, created_at);
        CREATE INDEX ON {TABLE}(source_resident_id, slot);
        CREATE INDEX ON {TABLE}(resident_id) WHERE execution_id <> '';
    """)


def close_message(c, holder, message_id):
    c.execute(f"DELETE FROM {TABLE} WHERE source_resident_id=%s AND source_message_id=%s",
              (holder, message_id))


def close_slot(c, holder, slot, *, native):
    c.execute(f"DELETE FROM {TABLE} WHERE source_resident_id=%s AND slot=%s "
              "AND (execution_id<>'')=%s", (holder, slot, native))


def record(c, rows):
    for row in rows:
        c.execute(
            f"INSERT INTO {TABLE} ({', '.join(Recipient._fields)}) "
            "VALUES (%s,%s,%s,%s,%s,%s,COALESCE(%s::timestamptz,now()),%s,%s) ON CONFLICT DO NOTHING",
            row,
        )
