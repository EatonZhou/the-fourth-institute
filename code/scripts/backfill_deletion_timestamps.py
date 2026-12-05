"""Recover missing deletion instants from the original deletion generation during maintenance."""
import argparse
import json

from psycopg import sql

from management_common.database.time import instant, iso_time
from management_common.portal.database import portal_database
from management_common.state import deletions
from management_common.tasks.schema import task_table


def _sources(conn, marker, archive):
    kind, rid, cause, actor = (marker[k] for k in ("kind", "resource_id", "cause", "deleted_by"))
    if archive is not None:
        row = conn.execute(sql.SQL("""SELECT deleted_at FROM {} WHERE kind=%s AND resource_id=%s
            AND cause=%s AND deleted_by=%s AND deleted_at IS NOT NULL""").format(archive),
            (kind, rid, cause, actor)).fetchall()
        for item in row:
            yield "archive.deleted_identities.deleted_at", item["deleted_at"]

    jobs = conn.execute(f"""SELECT kind,payload FROM {task_table()} WHERE kind=ANY(%s)
        AND task_id=%s AND actor=%s""", (deletions.cleanup_kinds(), cause, actor))
    for job in jobs:
        payload = job["payload"]
        for item in payload.get("objects", []):
            if item.get("kind") != kind or item.get("resource_id") != rid:
                continue
            if item.get("deleted_at") is not None:
                yield job["kind"] + ".objects.deleted_at", item["deleted_at"]
            project = payload.get("project") or {}
            if (kind == "project" and project.get("project_id") == rid and
                    project.get("deleted_by") == actor and project.get("deleted_at") is not None):
                yield job["kind"] + ".project.deleted_at", project["deleted_at"]


def migrate(conn, *, apply=False, archive_schema=None):
    # An optional read-only copy belongs to the same instance. Its records must
    # include kind, identity, generation and actor; an ID alone cannot prove reuse.
    archive = sql.Identifier(archive_schema, "deleted_identities") if archive_schema else None
    if apply:
        conn.execute(f"LOCK TABLE {deletions.table()} IN SHARE ROW EXCLUSIVE MODE")
        conn.execute(f"LOCK TABLE {task_table()} IN SHARE MODE")
    missing = f"FROM {deletions.table()} WHERE deleted_at IS NULL"
    rows = conn.execute("SELECT kind,resource_id,cause,deleted_by " + missing +
                        " ORDER BY kind,resource_id").fetchall()
    recovered, unresolved = [], []
    for row in rows:
        identity = {k: row[k] for k in ("kind", "resource_id", "cause")}
        facts = list(_sources(conn, row, archive))
        try:
            times = {instant(value) for _, value in facts}
        except (TypeError, ValueError, OverflowError):
            times = {None}
        if not facts:
            reason = ("Legacy marker preserved identity without an original deletion instant"
                      if row["cause"].startswith("legacy-deletion:") else "No timestamp from this deletion generation")
        elif len(times) != 1 or None in times:
            reason = "Conflicting or invalid timestamp evidence"
        else:
            stamp = times.pop()
            if apply:
                changed = deletions.restore_timestamp(conn, **identity, deleted_at=stamp)
                if changed is None or changed["deleted_at"] != stamp:
                    raise RuntimeError("Deletion generation changed during maintenance")
            recovered.append({**identity, "deleted_at": iso_time(stamp), "sources": sorted({s for s, _ in facts})})
            continue
        unresolved.append({**identity, "reason": reason, "evidence": [(s, str(v)) for s, v in facts]})
    remaining = conn.execute("SELECT count(*) AS n " + missing).fetchone()["n"]
    if remaining != (len(unresolved) if apply else len(rows)):
        raise RuntimeError("Missing deletion timestamp count changed unexpectedly")
    return {"apply": apply, "archive_schema": archive_schema, "before": len(rows),
            "remaining": remaining, "recovered": recovered, "unresolved": unresolved}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--archive-schema", help="Verified same-instance snapshot containing timestamped deletion records")
    args = parser.parse_args()
    db = portal_database(schema="resource_registry")
    with db.transaction() if args.apply else db.readonly_snapshot() as conn:
        result = migrate(conn, apply=args.apply, archive_schema=args.archive_schema)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
