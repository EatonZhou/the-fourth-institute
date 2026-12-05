"""Migrate creation journals and the Workspace move fence with Portal writers stopped.

Run from code with python -m scripts.migrate_creation_workspace_dependencies.
The default rehearses the entire transaction and rolls it back. Pass --apply to commit.
"""
import argparse
import json

from psycopg import sql

from management_common.portal.database import _database_schema, portal_database
from management_portal.resources.creation import _workspace_dependency_document, creation_operation_key
from management_portal.society_service import creation_intents
from management_portal.society_service.workspace_dependencies import install_workspace_move_fence


def resident_bindings(connection, row):
    candidates = connection.execute(
        creation_intents.intent_rows() + " AND t.kind IN (%s,%s) AND t.subject=%s AND t.payload->>'journal_id'=%s",
        (creation_intents.RESIDENT_TASK, creation_intents.FORK_TASK, row["resource_id"], row["operation_id"]),
    ).fetchall()
    if len(candidates) == 1:
        intent = candidates[0]
        snapshot = intent["snapshot"]
        if any(snapshot.get(field) for field in (
            "completed", "cancellation", "cancellation_requested", "workspace_preclaim_failed", "expiry_review",
        )) or intent["allocation_owner"]:
            raise ValueError(f'Frozen Resident allocation requires owner review: {row["operation_id"]}')
        record = snapshot.get("record") or {}
        if (intent["actor"] == row["actor"] == record.get("created_by")
                and record.get("resident_id") == row["resource_id"]
                and intent["scope_id"] == row["scope_id"] and intent["request"] == row["payload"]
                and creation_operation_key(intent["actor"], intent["operation_id"]) == row["operation_id"]
                and isinstance(record.get("workspace_bindings"), list)):
            return [binding["workspace_id"] for binding in record["workspace_bindings"]]
    raise ValueError(f'No matching frozen Resident bindings for {row["operation_id"]}')


def copy_bindings(row):
    payload = row["payload"]
    contents = payload.get("contents")
    if not isinstance(contents, dict) or contents.get("method") not in ("filesystem_copy", "git_worktree"):
        return None
    source = contents.get("source")
    if isinstance(source, dict) and not source.get("workspace_id") and source.get("path"):
        return None  # A path-only copy has no declared Workspace identity.
    if (not isinstance(source, dict) or not source.get("workspace_id")
            or len(row["artifacts"]) != 1 or row["artifacts"][0]["kind"] != "directory"
            or row["artifacts"][0]["path"] != payload.get("location")):
        raise ValueError(f'No matching frozen copy source and target for {row["operation_id"]}')
    return [source["workspace_id"]]


def migrate(connection):
    table = sql.Identifier(_database_schema("directory_lifecycle"), "resource_creations").as_string()
    society = sql.Identifier(_database_schema("society")).as_string()
    report = {"resident_declarations": 0, "copy_declarations": 0, "epoch_rows_removed": 0}
    if connection.execute("SELECT to_regclass(%s)", (table,)).fetchone()[0]:
        connection.execute(f"""ALTER TABLE {table}
            ADD COLUMN IF NOT EXISTS workspace_dependencies jsonb,
            ADD COLUMN IF NOT EXISTS created_at timestamptz NOT NULL DEFAULT now(),
            ADD COLUMN IF NOT EXISTS expiry_review text,
            ADD COLUMN IF NOT EXISTS society_checkpoint jsonb""")
        rows = connection.execute(f"""SELECT operation_id,resource_id,actor,scope_id,payload,artifacts
            FROM {table} WHERE NOT completed AND NOT aborted AND workspace_dependencies IS NULL
            ORDER BY operation_id FOR UPDATE""").fetchall()
        for row in rows:
            if row["resource_id"].startswith("resident_"):
                ids = resident_bindings(connection, row)
                counter = "resident_declarations"
            elif row["resource_id"].startswith("workspace_"):
                ids = copy_bindings(row)
                counter = "copy_declarations"
            else:
                continue
            if ids is not None:
                declaration = _workspace_dependency_document(ids)
                connection.execute(f"UPDATE {table} SET workspace_dependencies=%s WHERE operation_id=%s",
                                   (json.dumps(declaration), row["operation_id"]))
                report[counter] += 1

    tables = ("residents", "resident_workspace_bindings")
    if any(connection.execute("SELECT to_regclass(%s)", (f"{society}.{name}",)).fetchone()[0] for name in tables):
        search_path = connection.execute("SHOW search_path").fetchone()[0]
        connection.execute(f"SET LOCAL search_path TO {society}, public")
        install_workspace_move_fence(connection)
        connection.execute("SELECT set_config('search_path',%s,true)", (search_path,))
    meta = f"{society}.lineage_meta"
    if connection.execute("SELECT to_regclass(%s)", (meta,)).fetchone()[0]:
        report["epoch_rows_removed"] = connection.execute(
            f"DELETE FROM {meta} WHERE key=%s", ("workspace_binding_move_epoch",)
        ).rowcount
    return report


def run(*, apply):
    database = portal_database(schema="directory_lifecycle")
    with database.transaction() as connection:
        with connection.raw.transaction(force_rollback=not apply):
            return migrate(connection)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    print(json.dumps(run(apply=parser.parse_args().apply)))
