"""Backfill the Conversation settings projection in the Society writer shutdown window."""
import argparse
import json
import os

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from management_portal.society_service.resident import conversation_settings as projection


def migrate(db, *, apply):
    exists = db.execute("""
        SELECT EXISTS (SELECT FROM pg_attribute WHERE attrelid='conversation_states'::regclass
                       AND attname='runtime_settings_json' AND NOT attisdropped) AS present
    """).fetchone()["present"]
    current = "s.runtime_settings_json" if exists else "NULL::jsonb"
    checked = changed = 0
    query = f"""
        SELECT p.settings AS runtime_settings_json, {current} IS DISTINCT FROM p.settings AS differs
        FROM ({projection.SOURCE}) p LEFT JOIN conversation_states s USING (resident_id)
    """
    for row in db.execute(query):
        projection.runtime_settings(row)
        checked += 1
        changed += int(row["differs"])
    if apply:
        db.execute("ALTER TABLE conversation_states ADD COLUMN IF NOT EXISTS runtime_settings_json jsonb")
        projection.install(db)
        db.execute(f"INSERT INTO conversation_states(resident_id,runtime_settings_json) {projection.SOURCE} {projection.UPSERT}")
    return {"residents_checked": checked, "settings_to_project": changed}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--schema", default="society")
    args = parser.parse_args()
    with psycopg.connect(os.environ["PORTAL_DATABASE_URL"], row_factory=dict_row) as db:
        if not args.apply:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        db.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(args.schema)))
        print(json.dumps(migrate(db, apply=args.apply)))
