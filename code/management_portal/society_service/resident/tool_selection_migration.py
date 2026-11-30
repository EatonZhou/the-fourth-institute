"""Offline migration of current selections in the Society-owned configuration."""
from management_common.location_records import located_record
from ..lineage.data_columns import json_column


def migrate_selections(connection, transform, *, apply):
    query = """
        SELECT c.resident_id, c.execution_settings_json FROM resident_execution_configuration c
        WHERE c.execution_settings_json->'capability_config' ? 'tools'
        ORDER BY c.resident_id
    """
    rows = connection.execute(query + (" FOR UPDATE OF c" if apply else "")).fetchall()
    changed = 0
    for row in rows:
        settings = located_record(row["execution_settings_json"])
        config = settings["capability_config"]
        converted = transform(config["tools"])
        if converted != config["tools"]:
            changed += 1
            if apply:
                config["tools"] = converted
                connection.execute("UPDATE resident_execution_configuration SET execution_settings_json=%s "
                                   "WHERE resident_id=%s", (json_column(settings), row["resident_id"]))
    return changed
