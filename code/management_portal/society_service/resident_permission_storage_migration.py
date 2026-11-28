"""One-time permission maintenance under the Resident writer fence."""
from management_common.json_columns import json_value
from management_common.portal_database import portal_database
from management_portal.execution import resident_runtime_settings as settings
from .lineage_data_columns import json_column


DERIVED = settings.DERIVED_PERMISSION_FIELDS


RENAMED_DEFAULT = {"codex": "ask", "claude": "restricted", "kimi": "manual", "antigravity": "portal-tools-only"}


def conversion(old, backend):
    if old.get("permission_preset") == "default":
        if not backend:
            return {}, ["backend"]
        old = {**old, "permission_preset": RENAMED_DEFAULT.get(backend, "")}
        if old.get("profile") == "permissions:default":
            old.pop("profile")

    preset = settings._permission_preset_id(old)
    if old.get("permission_preset") and old["permission_preset"] != preset:
        return {}, ["permission_preset"]
    effective = settings._apply_permission_preset({}, preset)
    conflicts = [key for key in DERIVED if old.get(key) and old[key] != effective.get(key)
                 and not (key == "sandbox_explicit" and not old.get("sandbox"))]
    new = {key: value for key, value in old.items() if key not in DERIVED}
    new["permission_preset"] = preset
    return new, conflicts


def inspect_configuration(connection, *, apply=False):
    rows = connection.execute("""
        SELECT c.resident_id,c.execution_settings_json,r.backend
        FROM resident_execution_configuration c JOIN residents r USING (resident_id)
        WHERE execution_settings_json::jsonb ?| %s OR execution_settings_json::jsonb->>'permission_preset'='default'
        ORDER BY c.resident_id
    """ + (" FOR UPDATE OF c" if apply else ""), (list(DERIVED),)).fetchall()
    conflicts = {}
    defaults = 0
    for row in rows:
        old = json_value(row["execution_settings_json"])
        defaults += old.get("permission_preset") == "default"
        new, fields = conversion(old, row["backend"])
        if fields:
            conflicts[row["resident_id"]] = fields
        elif apply:
            connection.execute(
                "UPDATE resident_execution_configuration SET execution_settings_json=%s WHERE resident_id=%s",
                (json_column(new), row["resident_id"]),
            )
    if apply and conflicts:
        raise ValueError(conflicts)
    return {"pending": len(rows), "legacy_default": defaults, "conflicts": conflicts}


def inspect_creations(connection, table, *, apply=False):
    rows = connection.execute(f"""
        SELECT operation_id, snapshot#>>'{{record,backend}}' AS backend, snapshot->'runtime_settings' AS settings,
               snapshot#>'{{record,execution_settings}}' AS record_settings
        FROM {table}
        WHERE NOT (snapshot @> '{{"completed":true}}' OR snapshot ? 'cancellation')
          AND ((snapshot->'runtime_settings') ?| %s OR
               (snapshot#>'{{record,execution_settings}}') ?| %s OR
               snapshot#>>'{{runtime_settings,permission_preset}}'='default' OR
               snapshot#>>'{{record,execution_settings,permission_preset}}'='default')
        ORDER BY operation_id
    """ + (" FOR UPDATE" if apply else ""), (list(DERIVED), list(DERIVED))).fetchall()
    conflicts = {}
    defaults = 0
    for row in rows:
        defaults += any((row[column] or {}).get("permission_preset") == "default" for column in ("settings", "record_settings"))
        for column, path in (("settings", ["runtime_settings"]), ("record_settings", ["record", "execution_settings"])):
            old = row[column]
            if not old or (not set(old).intersection(DERIVED) and old.get("permission_preset") != "default"):
                continue
            new, fields = conversion(old, row["backend"])
            if fields:
                conflicts.setdefault(row["operation_id"], []).extend(".".join([*path, key]) for key in fields)
            elif apply:
                connection.execute(f"UPDATE {table} SET snapshot=jsonb_set(snapshot,%s,%s::jsonb,false) WHERE operation_id=%s",
                                   (path, json_column(new), row["operation_id"]))
    if apply and conflicts:
        raise ValueError(conflicts)
    return {"pending_creations": len(rows), "legacy_default_creations": defaults, "conflicts": conflicts}


def run(*, apply=False):
    from management_portal.execution.permission_snapshot_check import incompatible_snapshots
    blocked = incompatible_snapshots()
    db = portal_database(schema="lineage")
    lifecycle = portal_database(schema="directory_lifecycle")
    table = f'"{lifecycle.schema}".society_creation_intents'
    write = apply and not blocked
    with db.transaction() if write else db.readonly_snapshot() as conn:
        report = inspect_configuration(conn, apply=write)
        creations = inspect_creations(conn, table, apply=write)
        report["pending_creations"] = creations["pending_creations"]
        report["legacy_default_creations"] = creations["legacy_default_creations"]
        report["conflicts"].update(creations["conflicts"])
        report["conflicts"].update(blocked)
    return report
