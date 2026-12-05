"""Offline move journal cutover. Run from code with python -m scripts.migrate_move_operations."""
import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import stat

from psycopg import sql
from management_common.directory.paths import cleanup_path
from management_common.location_records import located_record
from management_common.portal.database import _database_schema, portal_database
from management_common.tasks import store
from management_portal.resources import knowledge_move_task as knowledge
from management_portal.resources.knowledge_move import _manifest
from management_portal.resources.registry_store import replace_current_owner_view
from management_portal.society_service import move_receipts as lineage


def _present(conn, schema, table):
    return conn.execute("SELECT to_regclass(format('%%I.%%I',%s::text,%s::text)) AS name",
                        (schema, table)).fetchone()["name"] is not None


def _receipt(conn, schema, operation, names, actor=None):
    if not _present(conn, schema, "instruction_executions"):
        return "", ""
    rows = conn.execute(sql.SQL("""
        SELECT caller,instruction_id FROM {} WHERE instruction=ANY(%s) AND status='committed'
        AND references_json->>'operation_id'=%s AND (%s::text IS NULL OR caller=%s)
        ORDER BY created_at,instruction_id
    """).format(sql.Identifier(schema, "instruction_executions")), (names, operation, actor, actor)).fetchall()
    if not rows or len({row["caller"] for row in rows}) != 1:
        return "", ""
    return rows[0]["caller"], rows[0]["instruction_id"]


def _knowledge_document(row):
    document = located_record(deepcopy(row["document_json"]))
    if row["collection"] != "knowledge_moves" or document["key"] != row["document_id"] or not document["plans"]:
        raise ValueError("Invalid source knowledge operation identity")
    for plan in document["plans"]:
        if "owned" not in plan:
            # Old checkpoints identify the primary by inode. Its former path
            # may already belong to another resource when this cutover runs.
            manifest = None
            if plan["phase"] not in {"cleaned", "aborted"}:
                source = cleanup_path(plan["source"])
                if source.is_dir():
                    raise ValueError("Legacy knowledge move primary is no longer a file")
                manifest = _manifest(source)
                if manifest and manifest[0][1:3] != plan.get("source_identity"):
                    raise ValueError("Legacy knowledge move primary identity changed")
                if manifest is None and plan["phase"] != "committed":
                    raise ValueError("Legacy knowledge move primary is missing")
            plan["owned"] = [
                {"source": plan["source"], "target": plan["target"], "kind": "file",
                 "manifest": manifest},
                {"source": plan["companion"], "target": plan["target_companion"], "kind": "directory",
                 "manifest": plan["companion_manifest"]},
            ]
    return document


def migrate(conn):
    registry = _database_schema("resource_registry")
    society = _database_schema("society")
    counts = {}
    for schema, table, kind in ((registry, "knowledge_move_records", knowledge.KIND),
                                (society, "lineage_move_operations", lineage.KIND)):
        if not _present(conn, schema, table):
            counts[table] = 0
            continue
        relation = sql.Identifier(schema, table)
        conn.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE").format(relation))
        rows = conn.execute(sql.SQL("SELECT * FROM {}").format(relation)).fetchall()
        for row in rows:
            if kind == knowledge.KIND:
                document = _knowledge_document(row)
                key = document["key"]
                actor = document["request"]["actor"]
                _, receipt = _receipt(conn, _database_schema("resource_instructions"), document["operation_id"],
                                      ["MoveKnowledgeItems", "UpdateKnowledgeFileName"], actor)
                previous = knowledge.read(conn, key)
                if previous is None:
                    knowledge.save(conn, document, instruction_id=receipt)
                copied = knowledge.read(conn, key)
            else:
                document = row["operation_json"]
                key = row["operation_id"]
                if document["operation_id"] != key or document["target_lineage_id"] != row["lineage_id"]:
                    raise ValueError("Invalid lineage batch receipt identity")
                actor, receipt = _receipt(conn, society, key, ["MoveLineageObjects"])
                if lineage.read(conn, key) is None:
                    lineage.save(conn, document, actor=actor, instruction_id=receipt)
                copied = lineage.read(conn, key)
            task = store.read_task(conn, kind, key)
            if (copied != document or task["result_ref"].get("operation_id") != document["operation_id"]
                    or (actor and task["actor"] != actor)):
                raise ValueError("Destination task conflicts with the source move")
        if kind == knowledge.KIND:
            replace_current_owner_view(conn, registry)
            conn.execute(sql.SQL("DELETE FROM {} WHERE collection='knowledge_moves'").format(
                sql.Identifier(registry, "registry_collections")))
        conn.execute(sql.SQL("DROP TABLE {}").format(relation))
        if _present(conn, schema, table):
            raise RuntimeError("Move journal cutover did not retire its source")
        counts[table] = len(rows)
    return counts


def clean_lock_files(root, *, apply):
    """Offline, after both old readers and writers have stopped; tolerate an interrupted sweep."""
    import fcntl
    directory = Path(root) / "knowledge-moves" / ".resource-locks"
    if directory.parent.is_symlink() or directory.is_symlink():
        raise ValueError("Refusing linked knowledge lock directory")
    if not directory.exists():
        return 0
    files = list(directory.iterdir())
    if any(not re.fullmatch(r"[0-9a-f]{64}\.lock", path.name)
           or not stat.S_ISREG(path.lstat().st_mode) for path in files):
        raise ValueError("Unexpected entry in the retired knowledge lock directory")
    for path in files:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as source:
            fcntl.flock(source, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if not os.path.samestat(os.fstat(source.fileno()), path.lstat()):
                raise ValueError("Legacy lock identity changed")
            if apply:
                path.unlink()
    if apply:
        directory.rmdir()
    return len(files)


class Preview(Exception):
    pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="commit after all assertions pass")
    parser.add_argument("--cleanup-locks", action="store_true", help="inspect or remove retired runtime knowledge lock files")
    args = parser.parse_args()
    db = portal_database(schema="resource_registry")
    try:
        with db.transaction() as conn:
            counts = migrate(conn)
            if not args.apply:
                raise Preview()
    except Preview:
        pass
    finally:
        db.close()
    if args.cleanup_locks:
        from management_common.instance.manifest import current_instance
        counts["retired_files"] = clean_lock_files(current_instance().root / "runtime", apply=args.apply)
    print(json.dumps({"committed": args.apply, "rows": counts}))


if __name__ == "__main__":
    main()
