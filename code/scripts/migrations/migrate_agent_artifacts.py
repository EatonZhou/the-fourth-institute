"""Move off-trace records and message overlays before compacting AgentData keys.

Run offline with AgentData's current writers stopped, in its schema-bound
transaction. Any failed comparison rolls back the entire migration.
"""
from __future__ import annotations

from management_common.json_columns import jsonb_text
from management_common.location_records import located_record
from management_portal.execution.agent_data.artifacts import TABLE_SQL, insert_records
from management_portal.execution.agent_data.data_segments import _decode_content
from management_portal.execution.agent_data.data_tables import initialize_agent_data
from management_portal.execution.message_projection import project_message

KINDS = "('artifact','notice','message_artifact')"


def _move_message_displays(connection):
    last = ""
    while True:
        rows = connection.execute("""
            SELECT o.operation_id,o.data_json,o.agent_id,o.session_ref,s.segment_id,s.metadata_json,s.content_type,
                   p.body,s.created_by_agent_id,a.operation_id AS notice_id,a.agent_id AS notice_owner
            FROM (SELECT * FROM agent_operations WHERE kind='message_artifact' AND operation_id>%s
                  ORDER BY operation_id LIMIT 128) o
            LEFT JOIN segments s ON 'message_artifact:' || s.segment_id=o.operation_id
                AND s.segment_id=substr(o.operation_id,18)
            LEFT JOIN payloads p ON p.payload_ref=s.content_ref
            LEFT JOIN agent_artifacts a ON a.kind='notice' AND a.operation_id=substr(o.operation_id,18)
            ORDER BY o.operation_id
        """, (last,)).fetchall()
        if not rows:
            return
        updates = []
        notices = []
        for row in rows:
            identity = row["segment_id"] or row["notice_id"]
            if (not identity or row["operation_id"] != "message_artifact:" + identity
                    or row["session_ref"] or (row["segment_id"] and row["notice_id"])
                    or row["agent_id"] != (row["created_by_agent_id"] or row["notice_owner"])):
                raise ValueError(f"Unresolved message artifact {row['operation_id']}")
            overlay = dict(row["data_json"])
            if row["segment_id"] and "content_parts" in overlay:
                facts = located_record(row["metadata_json"]).get("message", {})
                # Unwrapped provider inputs can recover their body from another
                # segment. An old overlay on such an input must stay explicit.
                if facts.get("role") == "agent":
                    content = _decode_content(bytes(row["body"]), row["content_type"])
                    parts = project_message(identity, facts, content)["content_parts"]
                    stored = jsonb_text(overlay["content_parts"], sort_keys=True)
                    if (jsonb_text(parts, sort_keys=True) == stored
                            and jsonb_text(located_record(overlay)["content_parts"], sort_keys=True) == stored):
                        del overlay["content_parts"]
            (updates if row["segment_id"] else notices).append({"id": identity, "overlay": overlay})
        for table, key, values in (("segments", "segment_id", updates), ("agent_artifacts", "operation_id", notices)):
            if values:
                changed = connection.execute(
                    f"UPDATE {table} dest SET chat_display=r.overlay FROM jsonb_to_recordset(%s::jsonb) "
                    f"r(id text,overlay jsonb) WHERE dest.{key}=r.id AND dest.chat_display IS NULL",
                    (jsonb_text(values),),
                )
                if changed.rowcount != len(values):
                    raise ValueError("Message display destination already has facts")
        last = rows[-1]["operation_id"]


def migrate(connection):
    """Run in the caller's transaction, with search_path set to the AgentData schema."""
    connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || ':schema-init',0))")
    if not connection.execute("SELECT to_regclass('agent_operations') AS table_name").fetchone()["table_name"]:
        initialize_agent_data(connection)
    connection.execute("LOCK TABLE agent_operations,operation_positions,segments IN ACCESS EXCLUSIVE MODE")
    if connection.execute("SELECT to_regclass('agent_artifacts') AS table_name").fetchone()["table_name"]:
        if connection.execute(f"SELECT 1 FROM agent_operations WHERE kind IN {KINDS} LIMIT 1").fetchone():
            raise ValueError("Both legacy and new artifact storage exist")
        return

    connection.executescript(TABLE_SQL)
    connection.execute("ALTER TABLE segments ADD COLUMN chat_display jsonb COMPRESSION lz4")
    for kind in ("artifact", "notice"):
        source = "SELECT * FROM agent_operations WHERE kind=%s"
        connection.execute(insert_records(source, notices=kind == "notice"), (kind,))

    if connection.execute("""
        SELECT 1 FROM agent_operations old LEFT JOIN agent_artifact_records new USING(operation_id)
        WHERE old.kind IN ('artifact','notice') AND
          ROW(old.kind,old.agent_id,old.session_ref,old.created_at,old.data_json) IS DISTINCT FROM
          ROW(new.kind,new.agent_id,new.session_ref,new.created_at,new.data_json) LIMIT 1
    """).fetchone():
        raise ValueError("Off-trace record could not be reconstructed exactly")
    _move_message_displays(connection)
    connection.executescript("""
        ALTER TABLE operation_positions
            DROP CONSTRAINT operation_positions_operation_id_fkey,
            ADD COLUMN source_kind text NOT NULL DEFAULT 'event' CHECK (source_kind IN ('event','artifact','notice'));
        UPDATE operation_positions p SET source_kind=a.kind FROM agent_artifacts a WHERE a.operation_id=p.operation_id;
    """)
    connection.execute(f"DELETE FROM agent_operations WHERE kind IN {KINDS}")
    connection.executescript("""
        ALTER TABLE operation_positions
            ADD COLUMN event_ref text GENERATED ALWAYS AS
                (CASE WHEN source_kind='event' THEN operation_id END) STORED REFERENCES agent_operations(operation_id),
            ADD COLUMN artifact_ref text GENERATED ALWAYS AS
                (CASE WHEN source_kind<>'event' THEN operation_id END) STORED REFERENCES agent_artifacts(operation_id);
        CREATE INDEX operation_positions_event_ref_idx ON operation_positions(event_ref) WHERE event_ref IS NOT NULL;
        CREATE INDEX operation_positions_artifact_ref_idx ON operation_positions(artifact_ref) WHERE artifact_ref IS NOT NULL;
    """)
    connection.execute(f"ALTER TABLE agent_operations ADD CHECK (kind NOT IN {KINDS})")


if __name__ == "__main__":
    from management_common.portal.database import portal_database

    portal_database(schema="agent").write(migrate)
