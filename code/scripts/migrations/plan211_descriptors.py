"""Offline, compare-and-swap conversion of collaboration descriptors and their index."""

import argparse
import hashlib
import json
import os
import re
from collections import Counter

import psycopg
from psycopg.rows import dict_row

REGISTRY = "resource_registry."
DESCRIPTORS = REGISTRY + "discovery_descriptors"
SOURCES = REGISTRY + "domain_live_records"
INDEX = "resource_release.resource_index_records"
COLLECTIONS = REGISTRY + "registry_collections"
SEQUENCE = REGISTRY + "registry_revision_seq"
DELETIONS = REGISTRY + "deleted_identities"
OWNERS = {"resident": ("society.residents", "resident_id"),
          "lineage": ("society.lineages", "lineage_id"),
          "family": ("society.families", "resource_id"),
          "workspace": ("workspace.workspaces", "workspace_id")}
KINDS = tuple(OWNERS)
REGISTRY_KINDS = ("family", "lineage", "resident", "domain_live_sources")
TABLES = (DESCRIPTORS, SOURCES, INDEX, COLLECTIONS, DELETIONS, *(t for t, _ in OWNERS.values()))


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def identity(conn, database):
    row = conn.execute("SELECT current_database() AS name, current_user AS role, "
                       "(SELECT oid FROM pg_database WHERE datname=current_database()) AS oid, "
                       "system_identifier FROM pg_control_system()").fetchone()
    if row["name"] != database:
        raise ValueError("Target database name differs")
    relations = {table: conn.execute("SELECT %s::regclass::oid AS oid", (table,)).fetchone()["oid"]
                 for table in (*TABLES, SEQUENCE)}
    return {**row, "relations": relations}


def rows(conn, table):
    if table == INDEX:
        return conn.execute(
            f"SELECT resource_id AS id, adapter AS collection, record_json AS body, 0 AS revision "
            f"FROM {INDEX} WHERE adapter='collaboration' OR record_json->>'resource_type'=ANY(%s) "
            "OR split_part(resource_id,'_',1)=ANY(%s) ORDER BY resource_id", (list(KINDS), list(KINDS)))
    return conn.execute(f"SELECT document_id AS id, collection, document_json AS body, revision "
                        f"FROM {table} ORDER BY collection,document_id")


def clean(row, table, owners, retired, counters):
    rid, collection, body = row["id"], row["collection"], row["body"]
    kind = rid.partition("_")[0]
    if (not re.fullmatch(r"(resident|lineage|family|workspace)_[a-f0-9]{12}", rid)
            or (kind, rid) not in owners or (kind, rid) in retired
            or not isinstance(body, dict) or body.get("resource_id") != rid):
        raise ValueError(f"{table} has a missing, retired or mismatched owner for {rid}")
    if not isinstance(body.get("attributes"), dict):
        raise ValueError(f"{table} has invalid attributes for {rid}")
    if table == INDEX:
        if (collection != "collaboration" or body.get("resource_type") != kind
                or body.get("source", {}).get("adapter") != collection
                or {"status", "deleted_at"}.intersection(body)):
            raise ValueError(f"Index source or type differs for {rid}")
        fields = body["attributes"]
    else:
        expected = "domain_live_sources" if table == SOURCES else kind
        if (kind == "workspace" or collection != expected or
                not 0 < row["revision"] <= counters.get(collection, 0) or
                {"status", "deleted_at"}.intersection(body["attributes"])):
            raise ValueError(f"Invalid registry identity, revision or attributes for {rid}")
        fields = body
    if fields.get("status", "active") not in ("active", "running", "creating") or fields.get("deleted_at") not in (None, ""):
        raise ValueError(f"Unexpected lifecycle for live owner {rid}")
    stripped = {k: v for k, v in fields.items() if k not in ("status", "deleted_at")}
    return {**body, "attributes": stripped} if table == INDEX else stripped


def inspect(conn, database):
    target = identity(conn, database)
    counters = {r["collection"]: r["revision"] for r in conn.execute(
        f"SELECT collection,revision FROM {COLLECTIONS} WHERE collection=ANY(%s)", (list(REGISTRY_KINDS),))}
    owners = {(kind, row["id"]) for kind, (table, key) in OWNERS.items()
              for row in conn.execute(f"SELECT {key} AS id FROM {table}")}
    retired = {(r["kind"], r["resource_id"]) for r in conn.execute(
        f"SELECT kind,resource_id FROM {DELETIONS} WHERE kind=ANY(%s)", (list(KINDS),))}
    before, after, counts = [], [], Counter()
    for table in (DESCRIPTORS, SOURCES, INDEX):
        for row in rows(conn, table):
            converted = clean(row, table, owners, retired, counters)
            key = [table, row["collection"], row["id"]]
            before.append([key, row["revision"], digest(row["body"])])
            after.append([key, digest(converted)])
            if row["body"] != converted:
                counts[table] += 1
    return {"migration": "plan211_descriptors", "identity": target, "counts": dict(counts),
            "source": digest([counters, before]), "result": digest(after)}


def convert(conn):
    for table in (DESCRIPTORS, SOURCES):
        groups = conn.execute(f"SELECT DISTINCT collection FROM {table} "
                              "WHERE document_json ?| ARRAY['status','deleted_at'] ORDER BY collection").fetchall()
        for group in groups:
            collection = group["collection"]
            next_revision = conn.execute(f"SELECT nextval('{SEQUENCE}') AS value").fetchone()["value"]
            revision = conn.execute(f"UPDATE {COLLECTIONS} SET revision=%s WHERE collection=%s "
                                    "AND revision < %s RETURNING revision",
                                    (next_revision, collection, next_revision)).fetchone()
            if revision is None:
                raise ValueError("Registry sequence is behind collection " + collection)
            conn.execute(f"UPDATE {table} SET document_json=document_json-'status'-'deleted_at',revision=%s "
                         "WHERE collection=%s AND document_json ?| ARRAY['status','deleted_at']",
                         (revision["revision"], collection))
    conn.execute(f"UPDATE {INDEX} SET record_json=jsonb_set(record_json,'{{attributes}}',"
                 "(record_json->'attributes')-'deleted_at'-'status') WHERE adapter='collaboration' "
                 "AND (record_json->'attributes') ?| ARRAY['status','deleted_at']")


def run(conn, action, database, receipt=None):
    if action not in ("dry-run", "apply", "verify"):
        raise ValueError("Unknown action")
    if action == "apply":
        conn.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        conn.execute("SET LOCAL lock_timeout='5s'")
        conn.execute("LOCK TABLE " + ", ".join(TABLES) + " IN SHARE ROW EXCLUSIVE MODE")
    else:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    plan = inspect(conn, database)
    if action == "dry-run":
        return plan
    if (not receipt or receipt.get("identity") != plan["identity"]
            or receipt.get("migration") != plan["migration"] or receipt.get("result") != plan["result"]):
        raise ValueError("Reviewed target or expected live content differs")
    if action == "apply" and plan["counts"]:
        if plan != receipt:
            raise ValueError("Reviewed source revisions or content changed")
        convert(conn)
        plan = inspect(conn, database)
    if plan["counts"] or plan["result"] != receipt["result"]:
        raise ValueError("Conversion postcondition failed")
    return plan


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("dry-run", "apply", "verify"))
    parser.add_argument("--database", required=True)
    parser.add_argument("--receipt", help="Reviewed dry-run JSON for apply or verify")
    args = parser.parse_args()
    if bool(args.receipt) != (args.action != "dry-run"):
        parser.error("Pass --receipt only for apply or verify")
    receipt = None
    if args.receipt:
        with open(args.receipt, encoding="utf-8") as stream:
            receipt = json.load(stream)
    with psycopg.connect(os.environ["PORTAL_DATABASE_URL"], row_factory=dict_row) as conn:
        report = run(conn, args.action, args.database, receipt)
    print(json.dumps(report, sort_keys=True))
