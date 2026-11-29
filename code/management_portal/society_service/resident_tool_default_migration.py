"""One activation transaction for the existing live Resident population."""
from management_common.json_columns import json_value
from .lineage_data_columns import json_column
from .resident_tool_defaults import CAPABILITIES, append_defaults, installed_defaults

MARKER = "resident_notice_board_research_map_defaults"


def registered_refs(records, installed, *, apply):
    refs = {}
    for rid, record in records.items():
        key = record.get("tool_key")
        if key not in installed:
            continue
        if key in refs or set(record["capabilities"]) != set(CAPABILITIES[key]):
            raise ValueError(f"Unexpected builtin declaration for {key}")
        refs[key] = rid
    missing = sorted(installed - refs.keys())
    if apply and missing:
        raise ValueError("Missing registered default Tools: " + ", ".join(missing))
    return refs


def migrate(connection, records, *, apply):
    installed = installed_defaults()
    refs = registered_refs(records, installed, apply=apply)
    pending = sorted(installed - refs.keys())
    if apply:
        claimed = connection.execute("INSERT INTO lineage_meta(key,value) VALUES (%s,'applied') "
                                     "ON CONFLICT DO NOTHING RETURNING key", (MARKER,)).fetchone()
        done = not claimed
    else:
        done = bool(connection.execute("SELECT 1 FROM lineage_meta WHERE key=%s", (MARKER,)).fetchone())
    if done:
        return {"previously_applied": True, "resident_updates": 0, "pending_registration": pending}

    count = 0
    query = """
        SELECT r.resident_id, EXISTS(SELECT 1 FROM project_lineage_entries p
            WHERE p.lineage_id=n.lineage_id) AS project_lineage
        FROM residents r LEFT JOIN lineage_nodes n ON n.node_id=r.resident_id
        WHERE r.deleted_at IS NULL ORDER BY r.resident_id
    """
    rows = connection.execute(query + (" FOR UPDATE OF r" if apply else "")).fetchall()
    for row in rows:
        rid = row["resident_id"]
        current = connection.execute("SELECT execution_settings_json FROM resident_execution_configuration "
                                     "WHERE resident_id=%s" + (" FOR UPDATE" if apply else ""), (rid,)).fetchone()
        if current is None:
            raise ValueError(f"Missing execution configuration for {rid}")
        settings = json_value(current["execution_settings_json"])
        updated = append_defaults(settings, installed=installed, project_lineage=row["project_lineage"], resolve=refs.get)
        if updated is settings:
            continue
        count += 1
        if apply:
            connection.execute("UPDATE resident_execution_configuration SET execution_settings_json=%s "
                               "WHERE resident_id=%s", (json_column(updated), rid))
    return {"previously_applied": False, "resident_updates": count,
            "pending_registration": pending}
