"""Explicit F5 cutover. Default is read-only; --apply is a bounded atomic move."""
import argparse
import json

import psycopg

from management_common.directory.deletion_schema import inspect_claims, merge_claims
from management_common.portal.database import _database_schema, portal_database_url


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='move the original table and retain the old writable address')
    args = parser.parse_args()
    options = '-c lock_timeout=1000 -c statement_timeout=10000'
    if not args.apply:
        options += ' -c default_transaction_read_only=on'
    with psycopg.connect(portal_database_url(), options=options) as connection:
        operation = merge_claims if args.apply else inspect_claims
        result = operation(connection, _database_schema('directory_deletion'), _database_schema('directory_lifecycle'))
    print(json.dumps({'applied': args.apply, **result}))


if __name__ == '__main__':
    main()
