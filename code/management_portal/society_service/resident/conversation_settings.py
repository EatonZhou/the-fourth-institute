"""The Conversation's read projection of the current Resident configuration."""
from management_common.location_records import located_record

from .settings_contract import runtime_settings_from_parts


SOURCE = """
    SELECT r.resident_id, jsonb_build_object(
        'backend', r.backend, 'execution', c.execution_settings_json, 'harness', c.harness_config_json
    ) AS settings FROM residents r JOIN resident_execution_configuration c USING (resident_id)
    WHERE r.deleted_at IS NULL
"""
UPSERT = """
    ON CONFLICT (resident_id) DO UPDATE SET runtime_settings_json = excluded.runtime_settings_json
    WHERE conversation_states.runtime_settings_json IS DISTINCT FROM excluded.runtime_settings_json
"""


def runtime_settings(row):
    settings = row["runtime_settings_json"] if row else None
    if not settings:
        return {}
    return runtime_settings_from_parts(
        located_record(settings["execution"] or {}), located_record(settings["harness"] or {}),
        backend=settings["backend"] or "",
    )


def install(connection):
    connection.execute(f"""
        CREATE OR REPLACE FUNCTION project_conversation_settings() RETURNS trigger
        LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
        BEGIN
            IF TG_TABLE_NAME = 'residents' AND to_jsonb(NEW)->>'deleted_at' IS NOT NULL THEN
                UPDATE conversation_states SET runtime_settings_json = NULL
                    WHERE resident_id = NEW.resident_id AND runtime_settings_json IS NOT NULL;
            ELSE
                INSERT INTO conversation_states(resident_id, runtime_settings_json)
                {SOURCE} AND r.resident_id = NEW.resident_id {UPSERT};
            END IF;
            RETURN NULL;
        END;
        $$
    """)
    connection.execute("""
        CREATE OR REPLACE TRIGGER conversation_settings_registration AFTER INSERT ON resident_execution_configuration
        FOR EACH ROW EXECUTE FUNCTION project_conversation_settings()
    """)
    connection.execute("""
        CREATE OR REPLACE TRIGGER conversation_settings_configuration
        AFTER UPDATE OF execution_settings_json, harness_config_json ON resident_execution_configuration
        FOR EACH ROW WHEN ((NEW.execution_settings_json, NEW.harness_config_json)
                       IS DISTINCT FROM (OLD.execution_settings_json, OLD.harness_config_json))
        EXECUTE FUNCTION project_conversation_settings()
    """)
    connection.execute("""
        CREATE OR REPLACE TRIGGER conversation_settings_identity AFTER UPDATE OF backend, deleted_at ON residents
        FOR EACH ROW WHEN ((NEW.backend, NEW.deleted_at) IS DISTINCT FROM (OLD.backend, OLD.deleted_at))
        EXECUTE FUNCTION project_conversation_settings()
    """)
