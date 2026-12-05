"""Retire the reviewed registry counters and the empty explanation media owner.

Run from code/ with the deployment's installed features selected. The manifest
pins the database, role, view, participating relations and individual counters.
"""
import argparse
import hashlib
import json
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from management_common.portal.database import _database_schema, portal_database_url
from management_portal.resources.registry_store import collection_tables, replace_current_owner_view

RETIRED = (
    "deliverable", "deliverable_revisions", "domain_tombstone_evidence",
    "domain_tombstone_quarantines", "domain_tombstone_sources", "project_deletions",
    "resource_discussion", "tool_versions",
)
MEDIA = "explanation_media_jobs"
MEDIA_KIND = "explanation_media_job"
KIND = "home_report.explanation_media"
PLAN = "plan_211a6e45be77/v3/metadata"


def snapshot(conn):
    registry = _database_schema("resource_registry")
    schema = sql.Identifier(registry)
    relations = {r["relname"]: [r["oid"], r["relkind"]] for r in conn.execute(
        "SELECT oid,relname,relkind FROM pg_class WHERE relnamespace=%s::regnamespace", (registry,))}
    tables = collection_tables()
    candidates = [*RETIRED, MEDIA_KIND]
    if set(candidates).intersection(tables):
        raise ValueError("A proposed retirement has an installed registry owner")
    owners = sorted(set(tables.values()))
    expected = {name: "r" for name in ["registry_collections", *owners]}
    expected["current_resource_documents"] = "v"
    media = relations.get(MEDIA)
    if media:
        expected[MEDIA] = "r"
    for name, kind in expected.items():
        if relations.get(name, [None, None])[1] != kind:
            raise ValueError("Unexpected registry object: " + name)
    tasks = sql.Identifier(_database_schema("business_tasks"), "tasks")
    view = sql.Identifier(registry, "current_resource_documents")
    view_sql = conn.execute("SELECT pg_get_viewdef(%s::oid) AS definition",
                            (relations["current_resource_documents"][0],)).fetchone()["definition"]
    # Reject unknown arms, filters or joins before regenerating this owner view.
    # With a pg_catalog-only search path, PostgreSQL qualifies every source.
    normalized = " ".join(view_sql.strip().rstrip(";").split())
    columns = ("collection", "document_id", "revision", "document_json")
    arms = normalized.split(" UNION ALL ")
    source_names = owners + ([MEDIA] if media else [])
    declared = []
    for name in source_names:
        qualifier = name + "." if len(source_names) > 1 else ""
        source = conn.execute("SELECT format('%%I.%%I', %s::text, %s::text) AS name",
                              (registry, name)).fetchone()["name"]
        declared.append("SELECT " + ", ".join(qualifier + col for col in columns) + " FROM " + source)
    if sorted(arms) != sorted(declared):
        raise ValueError("The installed current_resource_documents view differs from its declared owners")

    counters = conn.execute(sql.SQL("SELECT collection,revision,xmin::text AS version FROM {}.registry_collections "
                                    "WHERE collection=ANY(%s) ORDER BY collection").format(schema),
                            (candidates,)).fetchall()
    if media or counters:
        rights = conn.execute("""
            SELECT has_schema_privilege(%s,'CREATE') AS schema_write,
                   has_table_privilege(%s::oid,'DELETE') AS counters_write,
                   pg_has_role(c.relowner,'USAGE') AS owns_view,
                   NOT EXISTS(SELECT FROM pg_class WHERE oid=%s AND NOT pg_has_role(relowner,'USAGE')) AS owns_media
            FROM pg_class c WHERE c.oid=%s""", (registry, relations["registry_collections"][0],
                                                media[0] if media else 0, relations["current_resource_documents"][0])).fetchone()
        if not all(rights.values()):
            raise ValueError("The current role cannot replace the view, drop the media table or delete counters")
    if any(row["revision"] < 0 for row in counters):
        raise ValueError("Invalid retired revision")
    if conn.execute(sql.SQL("SELECT 1 FROM {} WHERE collection=ANY(%s) LIMIT 1").format(view),
                    (candidates,)).fetchone():
        raise ValueError("A retired collection still has a document")
    if media:
        shape = conn.execute("""
            SELECT attname,format_type(atttypid,atttypmod) AS type,attnotnull FROM pg_attribute
            WHERE attrelid=%s AND attnum>0 AND NOT attisdropped ORDER BY attnum""", (media[0],)).fetchall()
        if [(r["attname"], r["type"], r["attnotnull"]) for r in shape] != [
            ("collection", "text", True), ("document_id", "text", True),
            ("revision", "bigint", True), ("document_json", "jsonb", True),
        ]:
            raise ValueError("The media relation has an unexpected row type")
        if conn.execute("""
            SELECT 1 FROM pg_depend d JOIN pg_rewrite r ON d.classid='pg_rewrite'::regclass AND r.oid=d.objid
            WHERE d.refclassid='pg_class'::regclass AND d.refobjid=%s AND r.ev_class<>%s LIMIT 1
            """, (media[0], relations["current_resource_documents"][0])).fetchone():
            raise ValueError("Another view depends on the media owner")
    if media and conn.execute(sql.SQL("SELECT 1 FROM {} LIMIT 1").format(sql.Identifier(registry, MEDIA))).fetchone():
        raise ValueError("Media rows need individual reconciliation")
    if conn.execute(sql.SQL("SELECT 1 FROM {} WHERE kind=%s AND ended_at IS NULL AND "
                            "(subject IS DISTINCT FROM split_part(payload->>'address','/',1) OR NOT payload ? 'authoring_proof') LIMIT 1"
                            ).format(tasks), (KIND,)).fetchone():
        raise ValueError("An unfinished media task requires its old owner")
    db = conn.execute("SELECT current_database() AS name, current_user AS role, oid AS database_oid, "
                      "(SELECT system_identifier FROM pg_control_system()) AS cluster "
                      "FROM pg_database WHERE datname=current_database()").fetchone()
    identity = {**db, "schema": registry,
                "relations": {k: relations[k][0] for k in sorted(expected) if k != MEDIA},
                "tasks_oid": conn.execute("SELECT %s::regclass::oid AS oid",
                                          (tasks.as_string(conn),)).fetchone()["oid"]}
    return {"migration": PLAN, "identity": identity, "media_oid": media[0] if media else None,
            "view_sha256": hashlib.sha256(view_sql.encode()).hexdigest(), "counters": counters}


def execute(conn, action, receipt=None):
    if action not in ("apply", "verify", "dry-run"):
        raise ValueError("Unknown action")
    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ " +
                 ("READ WRITE" if action == "apply" else "READ ONLY"))
    conn.execute("SET LOCAL search_path=pg_catalog")
    conn.execute("SET LOCAL lock_timeout='5s'")
    schema = _database_schema("resource_registry")
    if action == "apply":
        # Lock the current projection (including its sources) before reading rows.
        for rel, mode in (("current_resource_documents", "ACCESS EXCLUSIVE"),
                          ("registry_collections", "SHARE ROW EXCLUSIVE")):
            conn.execute(sql.SQL("LOCK TABLE {} IN " + mode + " MODE").format(sql.Identifier(schema, rel)))
        conn.execute(sql.SQL("LOCK TABLE {} IN SHARE MODE").format(sql.Identifier(_database_schema("business_tasks"), "tasks")))
    plan = snapshot(conn)
    if action == "dry-run":
        return plan
    if not receipt or receipt.get("identity") != plan["identity"] or receipt.get("migration") != PLAN:
        raise ValueError("The reviewed database or installed owner identities differ")
    if plan["media_oid"] is not None or plan["counters"]:
        if action == "verify":
            raise ValueError("Retired metadata remains")
        if plan != receipt:
            raise ValueError("The reviewed view, media identity or counter version changed")
        if plan["media_oid"] is not None:
            replace_current_owner_view(conn, schema)
            conn.execute(sql.SQL("DROP TABLE {} RESTRICT").format(sql.Identifier(schema, MEDIA)))
        conn.execute(sql.SQL("DELETE FROM {} WHERE collection=ANY(%s)").format(
            sql.Identifier(schema, "registry_collections")), ([row["collection"] for row in plan["counters"]],))
        plan = snapshot(conn)
    if plan["media_oid"] or plan["counters"]:
        raise ValueError("Retirement postcondition failed")
    return plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("dry-run", "apply", "verify"))
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    receipt = None if args.mode == "dry-run" else json.loads(args.manifest.read_text())
    with psycopg.connect(portal_database_url(), row_factory=dict_row,
                         options="-c default_transaction_read_only=" + ("off" if args.mode == "apply" else "on")) as c:
        result = execute(c, args.mode, receipt)
    if args.mode == "dry-run":
        with args.manifest.open("x") as out:
            out.write(json.dumps(result, indent=2) + "\n")
    else:
        print(json.dumps(result))


if __name__ == "__main__":
    main()
