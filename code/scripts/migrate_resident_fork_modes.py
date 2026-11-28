"""Normalize Fork records once. Preview by default; --apply commits.

Select the instance with PORTAL_INSTANCE_ROOT. Quiesce creation during migration
and explicitly select pending creation intents with --intent-id; migration never
resumes or cancels a creation.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from management_common.portal_database import portal_database
from management_portal.society_service.resident_fork_migration import migrate as convert


class PreviewRollback(Exception):
    pass


def migrate(database, *, apply=False, intent_ids=()):
    result = {}
    try:
        with database.transaction() as connection:
            connection.execute("SET LOCAL lock_timeout='5s'")
            result = convert(connection, intent_ids=intent_ids)
            if not apply:
                raise PreviewRollback()
    except PreviewRollback:
        pass
    return {**result, "committed": apply}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--intent-id", action="append", default=[], help="Explicit pending creation operation ID; repeat for several")
    parser.add_argument("--list-intents", action="store_true", help="Read pending intent IDs and conversion eligibility only")
    parser.add_argument("--list-records", action="store_true", help="Read all derivation conversion eligibility and exact evidence gaps; no schema changes")
    args = parser.parse_args()
    database = portal_database(schema="lineage")
    if args.list_records:
        if args.apply or args.intent_id or args.list_intents:
            parser.error("--list-records cannot be combined with --apply, --intent-id or --list-intents")
        from management_portal.society_service.resident_fork_migration import inspect_fork_records
        with database.read() as connection:
            print(json.dumps(inspect_fork_records(connection), default=str))
    elif args.list_intents:
        if args.apply or args.intent_id:
            parser.error("--list-intents cannot be combined with --apply or --intent-id")
        from management_portal.society_service.creation_intents import inspect_fork_intents
        from management_portal.society_service.resident_fork_migration import canonical_record
        with database.read() as connection:
            print(json.dumps({"intents": inspect_fork_intents(connection, canonical_record)}))
    else:
        print(json.dumps(migrate(database, apply=args.apply, intent_ids=args.intent_id)))


if __name__ == "__main__":
    main()
