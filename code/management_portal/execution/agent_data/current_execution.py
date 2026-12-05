"""Resident execution observations live on the trace owner's row."""
from psycopg import sql

COLUMNS = (
    ("execution_id", "text"), ("status", "text"), ("created_at", "timestamptz"),
    ("started_at", "timestamptz"), ("finished_at", "timestamptz"),
    ("message_id", "text"), ("version", "bigint"),
)


def install(connection):
    schema = sql.Identifier(connection.execute("SELECT current_schema() AS schema").fetchone()["schema"])
    connection.execute("ALTER TABLE agents " + ", ".join(
        f"ADD COLUMN current_{name} {data_type}" for name, data_type in COLUMNS
    ))
    connection.execute(sql.SQL("""
        CREATE OR REPLACE FUNCTION observe_execution_change() RETURNS trigger
        LANGUAGE plpgsql SET search_path TO {} AS $$
        BEGIN
            IF TG_OP='DELETE' THEN
                UPDATE agents a SET (current_execution_id,current_status,current_created_at,
                    current_started_at,current_finished_at,current_message_id) = (
                    SELECT e.execution_id,e.status,e.created_at,e.started_at,e.finished_at,
                        (SELECT min(message_id) FROM execution_inputs WHERE execution_id=e.execution_id AND role='primary')
                    FROM executions e WHERE e.agent_id=OLD.agent_id
                    ORDER BY e.created_at DESC,e.execution_id DESC LIMIT 1
                ), current_version=pg_current_xact_id()::text::bigint
                WHERE a.agent_id=OLD.agent_id AND a.current_execution_id=OLD.execution_id;
            ELSE
                UPDATE agents SET current_status=NEW.status,current_execution_id=NEW.execution_id,
                    current_created_at=NEW.created_at,current_started_at=NEW.started_at,
                    current_finished_at=NEW.finished_at,current_version=pg_current_xact_id()::text::bigint,
                    current_message_id=CASE WHEN current_execution_id=NEW.execution_id THEN current_message_id END
                WHERE agent_id=NEW.agent_id AND (current_execution_id IS NULL OR
                    (NEW.created_at,NEW.execution_id)>=(current_created_at,current_execution_id));
            END IF;
            RETURN NULL;
        END $$""").format(schema))
    connection.execute(sql.SQL("""
        CREATE OR REPLACE FUNCTION observe_primary_input() RETURNS trigger
        LANGUAGE plpgsql SET search_path TO {} AS $$
        DECLARE ids text[];
        BEGIN
            IF TG_OP='INSERT' THEN ids:=ARRAY[NEW.execution_id];
            ELSIF TG_OP='DELETE' THEN ids:=ARRAY[OLD.execution_id];
            ELSE ids:=ARRAY[NEW.execution_id,OLD.execution_id]; END IF;
            UPDATE agents a SET current_message_id=(SELECT min(message_id) FROM execution_inputs
                WHERE execution_id=e.execution_id AND role='primary'),current_version=pg_current_xact_id()::text::bigint
            FROM executions e WHERE e.execution_id=ANY(ids) AND a.agent_id=e.agent_id
                AND a.current_execution_id=e.execution_id;
            RETURN NULL;
        END $$""").format(schema))
    for op, row in (("INSERT", "NEW"), ("DELETE", "OLD"), ("UPDATE OF status,started_at,finished_at", "NEW")):
        event = op.split()[0].lower()
        connection.execute(f"""CREATE TRIGGER observe_execution_{event} AFTER {op} ON executions
            FOR EACH ROW WHEN ({row}.agent_id ~ '^resident_[0-9a-f]{{12}}$')
            EXECUTE FUNCTION observe_execution_change()""")
    for op, predicate in (("INSERT", "NEW.role='primary'"), ("DELETE", "OLD.role='primary'"),
                          ("UPDATE OF execution_id,message_id,role", "OLD.role='primary' OR NEW.role='primary'")):
        connection.execute(f"""CREATE TRIGGER observe_input_{op.split()[0].lower()} AFTER {op} ON execution_inputs
            FOR EACH ROW WHEN ({predicate}) EXECUTE FUNCTION observe_primary_input()""")
