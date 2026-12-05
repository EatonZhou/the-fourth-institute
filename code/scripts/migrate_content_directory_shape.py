"""Validate or widen the installed directory-document constraint in one transaction."""
import argparse
import json

from psycopg import sql
from management_common.portal.database import portal_database
from management_portal.resources.content_directories import TABLE, _SHAPE


# pg_get_expr's canonical form for the currently declared constraint.
TARGET_EXPRESSION = (
    "(((document_json - ARRAY['id'::text, 'directories'::text, 'directory'::text, 'primary_file'::text]) = '{}'::jsonb) "
    "AND ((NOT (document_json ? 'primary_file'::text)) OR ((collection = 'knowledge'::text) AND "
    "(jsonb_typeof((document_json -> 'primary_file'::text)) = 'string'::text))))"
)


def migrate(connection, schema, *, apply):
    table = sql.Identifier(schema, TABLE)
    if apply:
        connection.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE").format(table))
    constraints = dict(connection.execute(
        "SELECT conname, pg_get_expr(conbin,conrelid) FROM pg_constraint "
        "WHERE conrelid=%s::regclass AND contype='c' AND convalidated", (table.as_string(),)).fetchall())
    old = "content_directory_records_document_json_check1"
    target = "content_directory_shape"
    if old not in constraints:
        if constraints.get(target) != TARGET_EXPRESSION:
            raise RuntimeError("Missing or unexpected content directory shape constraint")
        return {"pending": False}
    if constraints[old] != "((document_json - ARRAY['id'::text, 'directories'::text, 'directory'::text]) = '{}'::jsonb)" or target in constraints:
        raise RuntimeError("Unexpected content directory shape")
    if apply:
        connection.execute(sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}, ADD CONSTRAINT {} CHECK ({})")
                           .format(table, sql.Identifier(old), sql.Identifier(target), sql.SQL(_SHAPE)))
        if migrate(connection, schema, apply=False)["pending"]:
            raise RuntimeError("Directory shape migration did not complete")
    return {"pending": not apply, "constraint": old}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    db = portal_database(schema="resource_registry")
    with db.transaction() if args.apply else db.readonly_snapshot() as connection:
        result = migrate(connection, db.schema, apply=args.apply)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
