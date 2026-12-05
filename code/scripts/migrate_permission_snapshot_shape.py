"""Inspect the installed permission tables, or complete their final shape while writers are stopped."""
import argparse
import json

from psycopg import sql

from management_common.portal.database import portal_database
from management_portal.permission_system.engine.store import SCHEMA


def migrate(connection, schema, *, apply):
    def shape():
        rows = connection.execute("""
            SELECT c.relname, a.attname, a.attnotnull, format_type(a.atttypid,a.atttypmod) AS type
            FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
            JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND (c.relname,a.attname) IN
            (('state','singleton'),('state','path_version'),('user_authorizations','evidence'))
            AND NOT a.attisdropped""", (schema,)).fetchall()
        return {(r["relname"], r["attname"]): r for r in rows}

    def pending():
        columns = shape()
        if ("state", "singleton") not in columns or ("user_authorizations", "evidence") not in columns:
            raise RuntimeError("Install the permission tables before running this maintenance step")
        version = columns.get(("state", "path_version"))
        if version and (version["type"] != "bigint" or not version["attnotnull"]):
            raise RuntimeError("Unexpected permission.state.path_version definition")
        changes = []
        if not version:
            changes.append(("state", "ADD COLUMN path_version BIGINT NOT NULL DEFAULT 0"))
        if columns["user_authorizations", "evidence"]["attnotnull"]:
            changes.append(("user_authorizations", "ALTER COLUMN evidence DROP NOT NULL"))
        return changes

    if apply:
        for table in ("state", "user_authorizations"):
            connection.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE").format(sql.Identifier(schema, table)))
    changes = pending()
    if apply:
        for table, action in changes:
            connection.execute(sql.SQL("ALTER TABLE {} ").format(sql.Identifier(schema, table)) + sql.SQL(action))
        if pending():
            raise RuntimeError("Permission table migration did not reach its target shape")
    return {"apply": apply, "changes": changes}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    db = portal_database(schema=SCHEMA)
    with db.transaction() if args.apply else db.readonly_snapshot() as connection:
        result = migrate(connection, db.schema, apply=args.apply)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
