"""Explicit Resource relocation. Default preflight is a read-only transaction."""
import argparse
import json
import psycopg
from management_common.portal.database import portal_database_url


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--store',choices=('content-changes','resource-types'),required=True)
    mode=p.add_mutually_exclusive_group()
    mode.add_argument('--apply',action='store_true')
    mode.add_argument('--rollback',action='store_true')
    p.add_argument('--legacy-installers-retired',action='store_true')
    p.add_argument('--legacy-writers-retired',action='store_true')
    args=p.parse_args()
    if args.store=='content-changes':
        from management_portal.resources.content_change_storage import LAYOUT
        retired=args.legacy_installers_retired
    else:
        from management_portal.resources.resource_type_storage import LAYOUT
        retired=args.legacy_installers_retired and args.legacy_writers_retired
    with psycopg.connect(portal_database_url()) as c:
        if args.apply or args.rollback:receipt=LAYOUT.move(c,rollback=args.rollback,retired=retired)
        else:
            c.execute('SET TRANSACTION READ ONLY')
            receipt=LAYOUT.inspect(c)
    print(json.dumps({'operation':'apply' if args.apply else 'rollback' if args.rollback else 'preflight',**receipt}))


if __name__=='__main__':main()
