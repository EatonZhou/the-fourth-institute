"""Preview orphan identity folders; enqueue checked directories for inode-bound owner cleanup."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import stat

from psycopg import sql

from management_common.directory import dependencies
from management_common.directory.cleanup_store import DirectoryCleanupStore
from management_common.directory.paths import DirectoryComparison, cleanup_location, cleanup_path, validate_removal
from management_common.portal.database import portal_database
from management_common.portal.paths import path as portal_path
from management_common.state import deletions
from management_portal.society_service.lineage.storage import LINEAGE_ID_RE, PROJECT_LINEAGE_DIRECTORY


RESIDENT = re.compile(r"resident_(?:[0-9a-f]{12}|agent_(?:03796a|42bf37|77cbac))")


def folders():
    roots = [portal_path("lineages")]
    projects = portal_path("projects")
    if projects.is_dir():
        roots.extend(p / PROJECT_LINEAGE_DIRECTORY for p in projects.iterdir() if p.is_dir() and not p.is_symlink())
    for root in roots:
        if not root.is_dir() or root.resolve() != root:
            continue
        for lineage in root.iterdir():
            if not lineage.is_dir() or lineage.is_symlink():
                continue
            if LINEAGE_ID_RE.fullmatch(lineage.name):
                yield "lineage", lineage
            elif not ((lineage / "lineage.json").is_file() or RESIDENT.fullmatch(lineage.name)):
                continue
            container = lineage / "residents"
            if container.is_symlink() or not container.is_dir():
                continue
            for resident in container.iterdir():
                if RESIDENT.fullmatch(resident.name) and resident.is_dir() and not resident.is_symlink():
                    yield "resident", resident


def live_relation(schema, kind):
    if kind not in {"lineage", "resident"}:
        raise ValueError("Unsupported identity kind")
    return sql.Identifier(schema, kind + "s")


def examine(conn, schema, kind, path, queue):
    rid = path.name
    validate_removal(path)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or path.resolve() != path:
        raise ValueError("Expected a direct, non-symlink identity directory")
    table = live_relation(schema, kind)
    if conn.execute(sql.SQL("SELECT 1 FROM {} WHERE {}=%s").format(table, sql.Identifier(kind + "_id")), (rid,)).fetchone():
        return None
    marker = deletions.get(conn, kind, rid)
    location = cleanup_location(path)
    item = {"kind": kind, "id": rid, "location": location, "inode": [info.st_dev, info.st_ino],
            "cause": marker["cause"] if marker else None}
    if rid.startswith("resident_agent_"):
        item["defer"] = "Historical folder alias requires evidence of its canonical Resident identity"
        return item
    if kind == "lineage" and (path / "residents").exists():
        residents = path / "residents"
        if residents.is_symlink() or any(residents.iterdir()):
            item["defer"] = "Review enclosed Resident folders first"
            return item
    for row in dependencies.overlaps(conn, path, comparison=DirectoryComparison()):
        # The enclosing Workspace or identity remains in place, as in retire_identity_directory.
        # Any target, child, resource, reservation or other reference remains protected.
        parent = cleanup_path(row["location"])
        if row["kind"] in {"workspace", "identity"} and parent in path.parents:
            continue
        item["defer"] = "Registered directory dependency"
        break
    if queue.pending_at(path, connection=conn) or queue.reservations_at(path, connection=conn):
        item["defer"] = "Directory already claimed"
    return item


def inventory(db, queue):
    with db.readonly_snapshot() as conn:
        dependencies.require_ready(conn)
        live = {kind: {row[0] for row in conn.execute(sql.SQL("SELECT {} FROM {}").format(
            sql.Identifier(kind + "_id"), live_relation(db.schema, kind)))} for kind in ("resident", "lineage")}
        items = [examine(conn, db.schema, kind, root, queue)
                 for kind, root in folders() if root.name not in live[kind]]
    return sorted((item for item in items if item), key=lambda item: item["location"])


def apply_manifest(db, queue, items):
    # Match against the owner's actual path grammar, including both Project and standalone roots.
    found = {cleanup_location(root): (kind, root) for kind, root in folders()}
    receipts = []
    for item in items:
        if item.get("defer"):
            continue
        location = item["location"]
        operation_id = "retire-orphan-folder:" + hashlib.sha256(location.encode()).hexdigest()
        with db.transaction() as conn:
            queue.lock(conn)
            dependencies.require_ready(conn)
            prior = next((r for r in queue.status(owner_id=item["id"], connection=conn)
                          if r["operation_id"] == operation_id and r["location"] == location), None)
            if prior is not None:
                receipts.append({"location": location, "cleanup_id": prior["cleanup_id"], "state": prior["state"]})
                continue
            kind, root = found[location]
            conn.execute(sql.SQL("LOCK TABLE {}, {} IN SHARE MODE").format(
                live_relation(db.schema, "resident"), live_relation(db.schema, "lineage")))
            fresh = examine(conn, db.schema, kind, root, queue)
            # Several historical folders can belong to the same missing identity.
            cause = "retire-orphan-identity:" + item["id"]
            expected = dict(item)
            if fresh and expected["cause"] is None and fresh["cause"] == cause:
                expected["cause"] = cause
            if fresh != expected or fresh.get("defer"):
                raise ValueError(f"Identity, directory claims or inode changed at {location}")
            # The host operator is authenticated by PostgreSQL. No caller-provided actor or path is trusted.
            actor = "maintenance:" + conn.execute("SELECT session_user").fetchone()[0]
            if not fresh["cause"]:
                deletions.record(conn, kind, item["id"], cause=cause, deleted_by=actor, title=item["id"])
            queue.reserve(root, operation_id=operation_id, purpose="directory-cleanup", connection=conn)
            cid = queue.enqueue(root, owner_id=item["id"], operation_id=operation_id, actor=actor,
                                connection=conn, allocation_identity=item["inode"])
            if not deletions.get(conn, kind, item["id"]) or not queue.status(cleanup_id=cid, connection=conn):
                raise RuntimeError("Missing deletion marker or directory task")
            receipts.append({"location": location, "cleanup_id": cid, "state": "queued"})
    return receipts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", type=Path, metavar="REVIEWED_INVENTORY")
    args = parser.parse_args()
    db = portal_database(schema="society")
    queue = DirectoryCleanupStore()
    result = apply_manifest(db, queue, json.loads(args.apply.read_text())) if args.apply else inventory(db, queue)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
