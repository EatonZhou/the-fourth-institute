"""Drop the redundant unique constraint on payloads.sha256 (payload_ref already carries the digest)."""
import argparse
import json

from management_common.portal.database import portal_database


CONSTRAINT = 'payloads_sha256_key'
STATE = """
    SELECT (SELECT count(*) FROM pg_constraint WHERE conrelid='payloads'::regclass AND conname=%s) AS present,
           (SELECT pg_relation_size(indexrelid) FROM pg_stat_user_indexes
             WHERE schemaname=current_schema() AND indexrelname=%s) AS index_bytes,
           (SELECT idx_tup_read FROM pg_stat_user_indexes
             WHERE schemaname=current_schema() AND indexrelname=%s) AS rows_read_through_index,
           (SELECT count(*) FROM pg_constraint WHERE confrelid='payloads'::regclass AND contype='f'
               AND pg_get_constraintdef(oid) LIKE '%%(sha256)%%') AS foreign_keys_on_sha256
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='Drop the constraint and its index')
    args = parser.parse_args()
    database = portal_database(schema='agent')
    with database.readonly_snapshot() as connection:
        before = dict(connection.execute(STATE, (CONSTRAINT, CONSTRAINT, CONSTRAINT)).fetchone())
    result = {'mode': 'apply' if args.apply else 'preview', 'before': before}
    if args.apply and before['present']:
        if before['foreign_keys_on_sha256']:
            raise SystemExit('A foreign key references payloads(sha256); refusing to drop its unique constraint')
        with database.transaction() as connection:
            # The drop needs a brief exclusive lock. Give up instead of queueing every writer behind it.
            connection.execute("SET LOCAL lock_timeout = '5s'")
            connection.execute(f'ALTER TABLE payloads DROP CONSTRAINT IF EXISTS {CONSTRAINT}')
        with database.readonly_snapshot() as connection:
            result['after'] = dict(connection.execute(STATE, (CONSTRAINT, CONSTRAINT, CONSTRAINT)).fetchone())
    print(json.dumps(result, indent=2, default=str))


if __name__ == '__main__':
    main()
