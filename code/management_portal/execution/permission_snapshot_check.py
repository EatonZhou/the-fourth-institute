"""Read only resumable Resident request permission fields for the preset cutover."""
from management_common.portal_database import portal_database
from .contracts import TERMINAL_STATUSES
from .resident_runtime_settings import DERIVED_PERMISSION_FIELDS, _apply_permission_preset


def incompatible_snapshots(database=None):
    fields = [*DERIVED_PERMISSION_FIELDS, "permission_preset"]
    db = database or portal_database(schema="execution_runtime")
    with db.readonly_snapshot() as conn:
        rows = conn.execute("""
            SELECT execution_id,
                   (SELECT jsonb_object_agg(k,v) FROM jsonb_each(options) e(k,v)
                    WHERE k=ANY(%s)) AS permissions
            FROM executions
            CROSS JOIN LATERAL (SELECT NULLIF(request_json::text,'')::jsonb#>'{runtime_options,runtime_settings}' AS options) s
            WHERE status <> ALL(%s) AND NULLIF(request_json::text,'')::jsonb#>>'{metadata,resident_id}' IS NOT NULL
              AND options ?| %s
        """, (fields, sorted(TERMINAL_STATUSES), fields)).fetchall()
    conflicts = {}
    for row in rows:
        old = row["permissions"]
        preset = old.get("permission_preset", "")
        effective = _apply_permission_preset({}, preset)
        bad = [key for key in DERIVED_PERMISSION_FIELDS if old.get(key) and old[key] != effective.get(key)]
        if preset != effective.get("permission_preset", ""):
            bad.append("permission_preset")
        if bad:
            conflicts[row["execution_id"]] = bad
    return conflicts
