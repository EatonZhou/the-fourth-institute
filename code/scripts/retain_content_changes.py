"""Bounded, opt-in Resource receipt maintenance. No scheduled production deletes."""
import argparse
import json
from management_portal.resources.content_changes import ContentChangeStore
from management_portal.resources.content_retention import candidates,reclaim,restore,prepare_recovery_index


def main():
    p=argparse.ArgumentParser(description=__doc__)
    mode=p.add_mutually_exclusive_group()
    mode.add_argument('--prepare-index',action='store_true',help='Explicit concurrent index build; never deletes content')
    mode.add_argument('--apply',action='store_true')
    mode.add_argument('--restore',metavar='BACKUP')
    p.add_argument('--backup')
    p.add_argument('--writers-upgraded',action='store_true')
    p.add_argument('--days',type=int,default=7)
    p.add_argument('--limit',type=int,default=100)
    args=p.parse_args()
    store=ContentChangeStore()
    if args.prepare_index:result=prepare_recovery_index()
    elif args.restore:result=restore(store,args.restore)
    else:
        from management_portal.execution.service import get_execution_service
        def probe(identity):return get_execution_service().status(identity,include_events=False,include_result=False)
        if args.apply:
            if not args.backup:p.error('--apply requires a new durable --backup file')
            result=reclaim(store,days=args.days,limit=args.limit,probe=probe,backup_path=args.backup,writers_upgraded=args.writers_upgraded)
        else:result=candidates(store,days=args.days,limit=args.limit,probe=probe)
    print(json.dumps(result,ensure_ascii=False))


if __name__=='__main__':main()
