"""Offline conversion of preallocation rejections and saved permission bases.

From code/, run python -m scripts.migrations.plan211_compat --help.
The reviewed dry-run is a database- and row-version-bound manifest.
"""
import argparse
import json
from pathlib import Path
import re

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from management_common.canonical_json import canonical_json_digest
from management_common.portal.database import _database_schema, portal_database_url
from management_portal.permission_system.scheme.compiler import compile_scheme, rules_digest
from management_portal.permission_system.scheme.repository import installed, published_decisions


PLAN = "plan_211a6e45be77/v3/compat"
REVIEW = "Resident allocation expired before directory preparation; manual owner review required"
PLACEMENT = "@project_deliverable"
DRAFTS = "@deliverable_drafts"


def relation(domain, table):
    return f'"{_database_schema(domain)}".{table}'


def digest(value):
    return canonical_json_digest(value, ensure_ascii=True)


def current_basis(document):
    """Remove only the two retired built-in placements and their direct entries."""
    tree = document["trees"]["R"]
    nodes = []
    for node in tree["nodes"]:
        fields = {k: v for k, v in node.items() if k != "title"}
        if fields in ({"id": DRAFTS, "parent": "@portal"},
                      {"id": PLACEMENT, "parent": "@project", "each": "deliverable",
                       "under": "project", "otherwise": DRAFTS}):
            continue
        each = node.get("each")
        if (node["id"] in (PLACEMENT, DRAFTS) or each == "deliverable"
                or isinstance(each, list) and "deliverable" in each):
            raise ValueError("Custom retired placement requires owner review")
        nodes.append(node)
    if len(nodes) == len(tree["nodes"]):
        return document
    removed = {n["id"] for n in tree["nodes"]} - {n["id"] for n in nodes}
    if (any(n.get("parent") in removed or n.get("otherwise") in removed for n in nodes)
            or any(slot.get("r") in removed for slot in document["instructions"].values())):
        raise ValueError("Surviving rule depends on a retired placement")
    return {**document, "trees": {**document["trees"], "R": {**tree, "nodes": nodes}},
            "entries": [entry for entry in document["entries"] if entry.get("r") not in removed]}


def bases(c):
    def perm(table):
        return relation("permission", table)
    pub = c.execute(f"SELECT * FROM {perm('published_builtins')} WHERE singleton").fetchone()
    if not pub or canonical_json_digest({"documents": pub["documents"], "decisions": pub["decisions"]}) != pub["digest"]:
        raise ValueError("Invalid published permission identity or digest")
    declarations = published_decisions(pub["decisions"])
    # The joint cutover already migrated the active documents and instance
    # graph. A stale active policy needs its full owner migration, not a basis edit.
    for document in [*pub["documents"].values(), *(r["doc"] for r in c.execute(
            f"SELECT document AS doc FROM {perm('schemes')} UNION ALL "
            f"SELECT rules FROM {perm('scheme_sources')} WHERE rules IS NOT NULL"))]:
        if current_basis(document) != document:
            raise ValueError("Active permission document still contains retired placements")
    if c.execute(f"""SELECT 1 FROM {perm('scheme_nodes')} WHERE tree='R' AND
            (kind='deliverable' OR id IN (%s,%s) OR id ~ '^deliverable_[0-9a-f]{{12}}$')
            UNION ALL SELECT 1 FROM {perm('scheme_entries')} WHERE r_node IN (%s,%s)
            OR r_node ~ '^deliverable_[0-9a-f]{{12}}$'
            UNION ALL SELECT 1 FROM {perm('scheme_objects')} WHERE object_id ~ '^deliverable_[0-9a-f]{{12}}$'
            LIMIT 1""", (DRAFTS, PLACEMENT, DRAFTS, PLACEMENT)).fetchone():
        raise ValueError("Retired permission instance rows still exist")
    pending = []
    for row in c.execute(f"SELECT scheme_id,rules,rules_digest,xmin::text AS version "
                         f"FROM {perm('scheme_instances')} WHERE rules IS NOT NULL ORDER BY scheme_id"):
        current = current_basis(row["rules"])
        if current != row["rules"]:
            if row["rules"].get("scheme_id") != row["scheme_id"] or rules_digest(row["rules"]) != row["rules_digest"]:
                raise ValueError(f"Permission basis digest mismatch for {row['scheme_id']}")
            compile_scheme(installed(current, before=True, declarations=declarations),
                           instructions=declarations, before=True)
            pending.append(({"id": row["scheme_id"], "version": row["version"],
                             "before": digest(row["rules"]), "after": digest(current)}, current))
    return pending


def admissions(c):
    t = relation("business_tasks", "tasks")
    j = relation("directory_lifecycle", "resource_creations")
    rows = c.execute(f"""SELECT *, xmin::text AS version, deadline_at <= transaction_timestamp() AS due
        FROM {t} WHERE payload ? 'society_creation' AND (
          actor='' OR subject='' OR nullif(payload->>'journal_id','') IS NULL
          OR payload->>'journal_id' IS DISTINCT FROM 'resource-create:' ||
             encode(sha256(convert_to(actor,'UTF8') || decode('00','hex') || convert_to(task_id,'UTF8')),'hex')
          OR subject IS DISTINCT FROM coalesce(payload#>>'{{allocation,resident_id}}',
              payload#>>'{{allocation,record,resident_id}}',payload#>>'{{allocation,lineage_id}}','')
          OR (kind='resource-creation' AND NOT (payload->'allocation' ? 'record') AND
              nullif(payload#>>'{{allocation,lineage_id}}','') IS NULL))
        ORDER BY kind,task_id""").fetchall()
    pending = []
    for row in rows:
        key, data = row["task_id"], row["payload"]
        if not (row["kind"] == "resource-creation" and row["owner_service"] == "ResourceService"
                and re.fullmatch(r"resident:[0-9a-f]{64}", key)
                and row["actor"] == row["subject"] == "" and data.get("society_creation") is True
                and set(data) == {"allocation", "journal_id", "request", "scope_id", "society_creation"}
                and data["allocation"] == {} and data["journal_id"] is None
                and isinstance(data["request"].get("payload"), dict) and isinstance(data["scope_id"], str)
                and row["progress"] in ({}, {"society_checkpoint": {"workspace_preclaim_failed": True}})):
            raise ValueError(f"Unrecognized creation identity or frozen allocation {key}")
        if c.execute(f"""SELECT 1 FROM {j} WHERE resource_id='' OR operation_id='resource-create:' ||
                 encode(sha256(convert_to(actor,'UTF8') || decode('00','hex') || convert_to(%s::text,'UTF8')),'hex')
                 UNION ALL SELECT 1 FROM {t} WHERE kind='society.registration_compensation'
                 AND task_id=%s LIMIT 1""", (key, key)).fetchone():
            raise ValueError(f"A directory journal or compensation owns {key}")
        if (row["state"] == "failed" and row["due"] and row["ended_at"] is not None
                and row["result_ref"] == {"allocation_review": REVIEW} and row["last_error"] == REVIEW):
            continue
        if (row["state"] != "queued" or row["result_ref"] or row["ended_at"] or row["lease_owner"]
                or row["cancel_requested_at"] or row["merge_key"] or row["merged_inputs"]):
            raise ValueError(f"Creation generation is leased, cancelled or already disposed: {key}")
        pending.append({"id": key, "version": row["version"], "request_digest": digest(data),
                        "created": row["created_at"].isoformat(), "deadline": row["deadline_at"].isoformat(),
                        "eligible": row["due"]})
    return pending


def check_wall(c):
    allocations = relation("resource_lifecycle", "allocations")
    deleted = relation("resource_registry", "deleted_identities")
    live = relation("portal_wall", "wall_projects")
    bad = c.execute(f"""SELECT d.resource_id FROM {deleted} d
        LEFT JOIN {allocations} a ON a.resource_id=d.resource_id
        LEFT JOIN {live} w ON w.id=d.resource_id
        WHERE d.kind='wall' AND (a.resource_id IS NOT NULL OR d.owner_id<>'') AND (
            a.scope_id IS DISTINCT FROM d.owner_id OR w.id IS NOT NULL OR d.deleted_by=''
            OR d.deleted_at IS NULL OR d.project_id='' OR d.parent_id<>d.project_id
            OR split_part(d.cause,':',2)='') LIMIT 1""").fetchone()
    if bad:
        raise ValueError(f"WALL fixture deletion proof needs owner review: {bad['resource_id']}")


def inspect(c):
    identity = c.execute("""SELECT current_database() AS database,current_user AS role,
        oid::text AS database_oid,(SELECT system_identifier::text FROM pg_control_system()) AS cluster
        FROM pg_database WHERE datname=current_database()""").fetchone()
    rows = admissions(c)
    rules = bases(c)
    check_wall(c)
    return ({"plan": PLAN, "database": dict(identity), "tasks_schema": _database_schema("business_tasks"),
             "admissions": rows, "bases": [proof for proof, _ in rules]}, rules)


def execute(c, mode, reviewed=None):
    # The parent quiesces the participating owners before apply. Table locks
    # also fence concurrent inserts and generation changes until verification.
    if mode == "apply":
        names = {"business_tasks": ["tasks"], "directory_lifecycle": ["resource_creations"],
                 "permission": ["published_builtins", "scheme_entries", "scheme_instances", "scheme_nodes",
                                "scheme_objects", "scheme_sources", "schemes"],
                 "portal_wall": ["wall_projects"], "resource_lifecycle": ["allocations"],
                 "resource_registry": ["deleted_identities"]}
        tables = [relation(domain, name) for domain, group in names.items() for name in group]
        c.execute("LOCK TABLE " + ", ".join(tables) + " IN SHARE ROW EXCLUSIVE MODE")
    plan, rules = inspect(c)
    if mode == "dry-run":
        return plan
    if reviewed is None or any(plan[k] != reviewed.get(k) for k in ("plan", "database", "tasks_schema")):
        raise ValueError("Review belongs to a different database, schema, plan or role")
    if mode == "apply" and (plan["admissions"] or rules):
        if plan != reviewed or any(not row["eligible"] for row in plan["admissions"]):
            raise ValueError("Review changed or an admission can still be retried before its deadline")
        for row in plan["admissions"]:
            c.execute(f"""UPDATE {relation("business_tasks", "tasks")} SET state='failed',
                ended_at=transaction_timestamp(), updated_at=transaction_timestamp(),last_error=%s,
                result_ref=%s WHERE kind='resource-creation' AND task_id=%s AND xmin::text=%s""",
                      (REVIEW, Jsonb({"allocation_review": REVIEW}), row["id"], row["version"]))
        for proof, ruleset in rules:
            c.execute(f"""UPDATE {relation("permission", "scheme_instances")}
                SET rules=%s,rules_digest=%s WHERE scheme_id=%s AND xmin::text=%s""",
                      (Jsonb(ruleset), rules_digest(ruleset), proof["id"], proof["version"]))
        plan, _ = inspect(c)
    if plan["admissions"] or plan["bases"]:
        raise ValueError("Pending current-form conversions remain")
    for proof in reviewed["admissions"]:
        saved = c.execute(f"SELECT payload,result_ref,created_at,ended_at,state FROM {relation('business_tasks','tasks')} "
                          "WHERE kind='resource-creation' AND task_id=%s", (proof["id"],)).fetchone()
        if (not saved or saved["created_at"].isoformat() != proof["created"] or digest(saved["payload"]) != proof["request_digest"] or saved["state"] != "failed"
                or not saved["ended_at"] or saved["result_ref"] != {"allocation_review": REVIEW}):
            raise ValueError(f"Missing reviewed disposition: {proof['id']}")
    for proof in reviewed["bases"]:
        saved = c.execute(f"SELECT rules,rules_digest FROM {relation('permission','scheme_instances')} "
                          "WHERE scheme_id=%s", (proof["id"],)).fetchone()
        if not saved or digest(saved["rules"]) != proof["after"] or rules_digest(saved["rules"]) != saved["rules_digest"]:
            raise ValueError(f"Missing converted basis: {proof['id']}")
    return {"verified": True, "admissions": len(reviewed["admissions"]), "bases": len(reviewed["bases"])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("dry-run", "apply", "verify"))
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    reviewed = None if args.mode == "dry-run" else json.loads(args.manifest.read_text())
    readonly = "off" if args.mode == "apply" else "on"
    with psycopg.connect(portal_database_url(), row_factory=dict_row, options=
            f"-c default_transaction_read_only={readonly} -c lock_timeout=5s -c statement_timeout=60s") as c:
        c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        result = execute(c, args.mode, reviewed)
    if args.mode == "dry-run":
        with args.manifest.open("x") as out:
            json.dump(result, out, indent=2)
            out.write("\n")
    else:
        print(json.dumps(result))


if __name__ == "__main__":
    main()
