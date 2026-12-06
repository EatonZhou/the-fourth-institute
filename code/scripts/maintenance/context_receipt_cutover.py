"""Step 6. Check the selected instance, then convert its receipts with all writers stopped.

python -m scripts.maintenance.context_receipt_cutover --instance-id ID
Add --apply only inside the offline release window. The caller owns the backup.
"""
import argparse
import json

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from management_common.portal.database import _database_schema, portal_database_url
from management_common.portal.paths import path
from management_common.runtime_configuration import configuration
from scripts.migrate_release_state import migrate_preservation


def verify_reviews(root):
    terminal = {'passed', 'blocked', 'changes_requested', 'cancelled'}
    counts = {'reviews': 0, 'bindings': 0, 'private_terminal': 0}
    for file in (root / 'package-bindings').glob('*.json'):
        binding = json.loads(file.read_text())
        if binding.get('ambiguous') or not all(binding.get(k) for k in ('author', 'ref', 'version', 'review_id')):
            raise ValueError(f'Unresolved package binding: {file.name}')
        counts['bindings'] += 1
    for file in root.glob('*.json'):
        review = json.loads(file.read_text())
        if review.get('feedback_audience') != 'artifact_readers' and review.get('feedback_contract') != 'artifact-readers-v1':
            if review.get('status') not in terminal:
                raise ValueError(f'Drain private review before cutover: {file.name}')
            counts['private_terminal'] += 1
        counts['reviews'] += 1
    return counts


def verify_reservations(conn):
    reservations = sql.Identifier(_database_schema('service_invocations'), 'service_invocations')
    tasks = sql.Identifier(_database_schema('business_tasks'), 'tasks')
    if conn.execute(sql.SQL('SELECT 1 FROM {} LIMIT 1').format(reservations)).fetchone():
        raise ValueError('Frozen plan exists: retain issued fingerprint and message identities before cutover')
    if conn.execute(sql.SQL("SELECT 1 FROM {} WHERE kind IN (%s,%s) AND ended_at IS NULL LIMIT 1").format(tasks),
                    ('society.service_invocation', 'society.service_invocation_cancel')).fetchone():
        raise ValueError('Service invocation still in progress')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--instance-id', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    instance = configuration().manifest
    if instance.document['instance_id'] != args.instance_id:
        raise ValueError('Instance identity differs')
    with psycopg.connect(portal_database_url(), row_factory=dict_row) as conn:
        if not args.apply:
            conn.execute('SET TRANSACTION READ ONLY')
        verify_reservations(conn)
        result = verify_reviews(path('features') / 'quality-reviews')
        result['receipts'] = migrate_preservation(conn, _database_schema, apply=args.apply)
        if args.apply and migrate_preservation(conn, _database_schema, apply=False):
            raise ValueError('Receipt conversion did not converge')
    print(json.dumps({**result, 'instance_id': args.instance_id, 'applied': args.apply}))


if __name__ == '__main__':
    main()
