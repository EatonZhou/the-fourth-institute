"""Latest execution fact per Resident, maintained with its execution and primary input."""

from psycopg import sql


def install(connection):
    if connection.execute(
        "SELECT to_regclass(current_schema() || '.current_execution_observations') AS relation"
    ).fetchone()["relation"]:
        return
    connection.execute("""CREATE TABLE current_execution_observations (
        agent_id TEXT PRIMARY KEY, execution_id TEXT NOT NULL, status TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL, started_at TIMESTAMPTZ, finished_at TIMESTAMPTZ,
        message_id TEXT, version BIGINT NOT NULL DEFAULT (pg_current_xact_id()::text::bigint))""")
    # A trigger also runs when an input is attached through a schema-qualified
    # owner port. Pin function lookup to the installation schema.
    schema = sql.Identifier(connection.execute("SELECT current_schema() AS schema").fetchone()["schema"])
    connection.execute(
        sql.SQL("""
        CREATE FUNCTION observe_execution_change() RETURNS trigger LANGUAGE plpgsql SET search_path TO {} AS $$
        BEGIN
            IF TG_OP='DELETE' THEN
                DELETE FROM current_execution_observations
                WHERE agent_id=OLD.agent_id AND execution_id=OLD.execution_id;
                IF FOUND THEN
                    INSERT INTO current_execution_observations(agent_id,execution_id,status,created_at,started_at,finished_at,message_id)
                    SELECT e.agent_id,e.execution_id,e.status,e.created_at,e.started_at,e.finished_at,i.message_id
                    FROM executions e LEFT JOIN execution_inputs i ON i.execution_id=e.execution_id AND i.role='primary'
                    WHERE e.agent_id=OLD.agent_id ORDER BY e.created_at DESC,e.execution_id DESC,i.message_id LIMIT 1
                    ON CONFLICT DO NOTHING;
                END IF;
                RETURN OLD;
            END IF;
            INSERT INTO current_execution_observations AS o(agent_id,execution_id,status,created_at,started_at,finished_at)
            VALUES(NEW.agent_id,NEW.execution_id,NEW.status,NEW.created_at,NEW.started_at,NEW.finished_at)
            ON CONFLICT(agent_id) DO UPDATE SET execution_id=excluded.execution_id,status=excluded.status,
              created_at=excluded.created_at,started_at=excluded.started_at,finished_at=excluded.finished_at,
              version=excluded.version, message_id=CASE WHEN excluded.execution_id=o.execution_id THEN o.message_id END
            WHERE (excluded.created_at,excluded.execution_id)>=(o.created_at,o.execution_id);
            RETURN NEW;
        END $$""").format(schema)
    )
    connection.execute(
        sql.SQL("""
        CREATE FUNCTION observe_primary_input() RETURNS trigger LANGUAGE plpgsql SET search_path TO {} AS $$
        DECLARE eid text;
        BEGIN
            eid := COALESCE(NEW.execution_id,OLD.execution_id);
            UPDATE current_execution_observations o SET version=pg_current_xact_id()::text::bigint, message_id=(
                SELECT min(message_id) FROM execution_inputs WHERE execution_id=eid AND role='primary'
            ) FROM executions e WHERE e.execution_id=eid AND o.agent_id=e.agent_id AND o.execution_id=eid;
            RETURN NULL;
        END $$""").format(schema)
    )
    connection.execute("""CREATE TRIGGER observe_execution AFTER INSERT OR DELETE OR UPDATE OF status,started_at,finished_at
        ON executions FOR EACH ROW EXECUTE FUNCTION observe_execution_change()""")
    connection.execute("""CREATE TRIGGER observe_primary_input_insert AFTER INSERT ON execution_inputs FOR EACH ROW
        WHEN (NEW.role='primary') EXECUTE FUNCTION observe_primary_input()""")
    connection.execute("""CREATE TRIGGER observe_primary_input_delete AFTER DELETE ON execution_inputs FOR EACH ROW
        WHEN (OLD.role='primary') EXECUTE FUNCTION observe_primary_input()""")
    connection.execute("""CREATE TRIGGER observe_primary_input_edit AFTER UPDATE OF role,message_id ON execution_inputs
        FOR EACH ROW WHEN (NEW.role='primary' OR OLD.role='primary') EXECUTE FUNCTION observe_primary_input()""")
    connection.execute("""INSERT INTO current_execution_observations(agent_id,execution_id,status,created_at,started_at,finished_at,message_id)
        SELECT e.agent_id,e.execution_id,e.status,e.created_at,e.started_at,e.finished_at,
          (SELECT min(message_id) FROM execution_inputs WHERE execution_id=e.execution_id AND role='primary')
        FROM (SELECT DISTINCT ON (agent_id) * FROM executions ORDER BY agent_id,created_at DESC,execution_id DESC) e""")
