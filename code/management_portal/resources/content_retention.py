"""Explicit retention of redundant Resource receipts, never conversation history.

F4 requests a short period but specifies no duration. Seven days AFTER durable
consumer acknowledgement is this implementation's minimum retry grace. Knowledge
version evidence has no Design expiry and remains protected indefinitely.
No scheduler calls this module; default CLI is statistics only.
"""
from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path

from management_common.terminal_status import TERMINAL_STATUSES
from .content_change_storage import LAYOUT

MIN_DAYS = 7
MAX_BATCH = 100


def _json(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,default=str)


def tables():
    from .registry_relocation import name
    schema=LAYOUT.schemas[1]
    return name(schema,'content_change_retention'),name(schema,'content_change_pins')


def install(db):
    with LAYOUT.connection(db) as (c,table):
        state,pins=tables()
        c.execute("SET LOCAL lock_timeout='2s'")
        c.execute(f'''CREATE TABLE IF NOT EXISTS {state} (
            change_id TEXT PRIMARY KEY REFERENCES {table}(change_id) ON DELETE CASCADE,
            recorded_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            committed_at TIMESTAMPTZ, message_id TEXT, terminal_status TEXT,
            protected_version BOOLEAN NOT NULL)''')
        c.execute(f'CREATE INDEX IF NOT EXISTS content_retention_age ON {state}(committed_at) WHERE committed_at IS NOT NULL AND NOT protected_version')
        c.execute(f'''CREATE TABLE IF NOT EXISTS {pins} (
            change_id TEXT NOT NULL REFERENCES {table}(change_id),
            reason TEXT NOT NULL, PRIMARY KEY(change_id,reason))''')



def prepare_recovery_index():
    """Optional explicit maintenance, never called by startup or append.

    Concurrent construction keeps ordinary old/new writers running. A session
    gate holds the existing physical layout stable; a failed/invalid index is
    reported for explicit operator repair, never treated as installed.
    """
    import psycopg
    from management_common.portal.database import portal_database_url
    from .registry_relocation import name
    with psycopg.connect(portal_database_url(), autocommit=True) as c:
        key=LAYOUT.schemas[0]+':registry-relocation'
        c.execute('SELECT pg_advisory_lock_shared(hashtextextended(%s,0))',(key,))
        try:
            c.execute("SET lock_timeout='2s'")
            c.execute("SET statement_timeout='60s'")
            table=LAYOUT.address(c)
            schema=c.execute('SELECT n.nspname FROM pg_class t JOIN pg_namespace n ON n.oid=t.relnamespace WHERE t.oid=%s::regclass',(table,)).fetchone()[0]
            indexes=[]
            for label, definition in (
                ('content_changes_execution','(execution_id,actor,ordinal)'),
                ('content_recovery_ids',"USING gin ((payload->'version_recovery_change_ids'))"),
            ):
                index=name(schema,label)
                c.execute(f'CREATE INDEX CONCURRENTLY IF NOT EXISTS {label} ON {table} {definition}')
                valid=c.execute('SELECT indisvalid,indrelid=%s::regclass FROM pg_index WHERE indexrelid=%s::regclass',(table,index)).fetchone()
                if valid!=(True,True):
                    raise RuntimeError('Recovery index incomplete; inspect and repair explicitly before retry')
                indexes.append(index)
        finally:
            c.execute('SELECT pg_advisory_unlock_shared(hashtextextended(%s,0))',(key,))
    return {'indexes':indexes,'valid':True}

def protect_references(c,table,ids,reason):
    """Acquire target row locks before persisting a reference; missing IDs reject."""
    _,pins=tables()
    ids=sorted(set(ids))
    if not ids:return
    rows=c.execute(f'SELECT change_id FROM {table} WHERE change_id=ANY(%s) ORDER BY change_id FOR KEY SHARE',(ids,)).fetchall()
    if [r[0] for r in rows]!=ids:
        raise ValueError('Content recovery evidence missing; no reference committed')
    for identity in ids:
        c.execute(f'INSERT INTO {pins}(change_id,reason) VALUES(%s,%s) ON CONFLICT DO NOTHING',(identity,reason))


def recorded(c,table,change):
    state,_=tables()
    # Future damage can require a chain not yet explicitly referenced. The formal
    # Knowledge contract has no age bound. Unknown version shapes are protected.
    # Append historically accepts non-snapshot JSON shapes. Keep those opaque
    # records protected instead of failing the ordinary writer after its INSERT.
    version=any(not isinstance(change.get(side),dict) or bool(change[side].get('version'))
                for side in ('before','after'))
    c.execute(f'INSERT INTO {state}(change_id,protected_version) VALUES(%s,%s)',(change['change_id'],version))
    protect_references(c,table,change.get('version_recovery_change_ids') or [],'recovery:'+change['change_id'])


def acknowledge(store,execution_id,actor,change_ids,message_id,probe):
    if not message_id or not isinstance(change_ids,list) or not change_ids or len(change_ids)>10000 or any(not isinstance(x,str) or not x for x in change_ids):raise ValueError('Committed card identity and bounded IDs required')
    snapshot=probe(execution_id)
    status=snapshot.get('status')
    if status not in TERMINAL_STATUSES or (snapshot.get('request') or {}).get('agent_id')!=actor:
        raise ValueError('Execution is not a verified terminal execution for this actor')
    state,_=tables()
    with LAYOUT.connection(store.database) as (c,table):
        ids=sorted(set(change_ids))
        rows=c.execute(f'SELECT change_id FROM {table} WHERE execution_id=%s AND actor=%s AND change_id=ANY(%s) ORDER BY change_id FOR UPDATE',(execution_id,actor,ids)).fetchall()
        if [r[0] for r in rows]!=ids:raise ValueError('Card confirmation does not match receipt ownership')
        updated=c.execute(f'''UPDATE {state} SET committed_at=coalesce(committed_at,clock_timestamp()),
                      message_id=coalesce(message_id,%s),terminal_status=%s WHERE change_id=ANY(%s)''',(message_id,status,ids))
    return {'confirmed':updated.rowcount,'protected_legacy':len(ids)-updated.rowcount}


def _limits(days,limit):
    if type(days) is not int or days<MIN_DAYS:raise ValueError('Retention must be at least seven days after confirmation')
    if type(limit) is not int or not 1<=limit<=MAX_BATCH:raise ValueError('Batch must contain 1 to 100 rows')


def _candidates(c,table,days,limit,lock=False):
    state,pins=tables()
    # Missing state/ack, retained Knowledge versions, all explicit/live legacy
    # references and the retry grace are independent reasons to retain.
    return c.execute(f'''SELECT t.ordinal,t.change_id,t.execution_id,t.actor,t.payload
        FROM {table} t JOIN {state} s USING(change_id)
        WHERE s.committed_at < clock_timestamp() - %s
          AND s.recorded_at < clock_timestamp() - %s AND NOT s.protected_version
          AND s.terminal_status IN ('completed','failed','cancelled')
          AND NOT EXISTS(SELECT 1 FROM {pins} p WHERE p.change_id=t.change_id)
          AND NOT EXISTS(SELECT 1 FROM {table} r WHERE r.payload->'version_recovery_change_ids' ? t.change_id)
        ORDER BY t.ordinal LIMIT %s {'FOR UPDATE OF t SKIP LOCKED' if lock else ''}''',
        (timedelta(days=days),timedelta(days=days),limit)).fetchall()


def _row(row):
    return dict(zip(('ordinal','change_id','execution_id','actor','payload'),row))


def candidates(store,*,days=MIN_DAYS,limit=MAX_BATCH,probe):
    _limits(days,limit)
    import psycopg
    from management_common.portal.database import portal_database_url
    with psycopg.connect(portal_database_url()) as c:
        c.execute('SET TRANSACTION READ ONLY')
        LAYOUT.gate(c)
        table=LAYOUT.address(c)
        rows=[_row(r) for r in _candidates(c,table,days,limit)]
    result=[];protected=[]
    for row in rows:
        snapshot=probe(row['execution_id'])
        if snapshot.get('status') not in TERMINAL_STATUSES or (snapshot.get('request') or {}).get('agent_id')!=row['actor']:
            protected.append(row['change_id']);continue
        result.append({k:v for k,v in row.items() if k!='payload'})
    return {'eligible':result,'execution_protected':protected,'limit':limit,'retention_days':days,'scope':'bounded window, not total table count'}


def _archive(path,rows):
    path=Path(path)
    payload={'schema':'tfi.content-retention-backup.v1','rows':rows}
    raw=_json(payload).encode()
    fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    try:
        with os.fdopen(fd,'wb') as f:f.write(raw);f.flush();os.fsync(f.fileno())
        directory=os.open(path.parent,os.O_RDONLY)
        try:os.fsync(directory)
        finally:os.close(directory)
    except BaseException:
        # A possibly durable file is left for inspection, never overwritten.
        raise
    return hashlib.sha256(raw).hexdigest()


def reclaim(store,*,days=MIN_DAYS,limit=MAX_BATCH,probe,backup_path,writers_upgraded=False):
    _limits(days,limit)
    if not writers_upgraded:raise ValueError('Explicit compatible writer/reader rollout confirmation required')
    # RPC stays outside Resource row locks. Terminal outcomes are immutable for an
    # execution ID; retries create a new execution. Unknown/unavailable fails shut.
    preview=candidates(store,days=days,limit=limit,probe=probe)
    allowed={row['change_id'] for row in preview['eligible']}
    with LAYOUT.connection(store.database) as (c,table):
        c.execute("SET LOCAL lock_timeout='1s'");c.execute("SET LOCAL statement_timeout='10s'")
        locked=[_row(r) for r in _candidates(c,table,days,limit,lock=True)]
        rows=[r for r in locked if r['change_id'] in allowed]
        state,pins=tables()
        # A pin may have committed while FOR UPDATE waited. Recheck under row locks
        # in a new statement snapshot; no reference writer can now pass KEY SHARE.
        rows=[r for r in rows if not c.execute(f'SELECT 1 FROM {pins} WHERE change_id=%s',(r['change_id'],)).fetchone()]
        digest=_archive(backup_path,rows)  # durable source copy BEFORE delete/commit
        for row in rows:c.execute(f'DELETE FROM {table} WHERE change_id=%s',(row['change_id'],))
    return {'deleted':len(rows),'change_ids':[r['change_id'] for r in rows],'backup_sha256':digest}


def restore(store,backup_path):
    raw=Path(backup_path).read_bytes();data=json.loads(raw)
    if data.get('schema')!='tfi.content-retention-backup.v1' or not isinstance(data.get('rows'),list) or len(data['rows'])>MAX_BATCH:
        raise ValueError('Invalid bounded content backup')
    state,_=tables()
    with LAYOUT.connection(store.database) as (c,table):
        c.execute("SET LOCAL lock_timeout='1s'");c.execute("SET LOCAL statement_timeout='10s'")
        for row in data['rows']:
            prior=c.execute(f'SELECT ordinal,change_id,execution_id,actor,payload FROM {table} WHERE change_id=%s FOR UPDATE',(row['change_id'],)).fetchone()
            if prior:
                if _row(prior)!=row:raise ValueError('Existing content differs; restore never overwrites')
                c.execute(f'UPDATE {state} SET recorded_at=clock_timestamp(),committed_at=NULL,message_id=NULL,terminal_status=NULL WHERE change_id=%s',(row['change_id'],))
                continue
            c.execute(f'INSERT INTO {table}(ordinal,change_id,execution_id,actor,payload) VALUES(%s,%s,%s,%s,%s)',
                      (row['ordinal'],row['change_id'],row['execution_id'],row['actor'],_json(row['payload'])))
            recorded(c,table,row['payload'])
        # Restored rows have no consumer acknowledgement: protect until explicitly
        # confirmed again, without altering the sequence or any conversation data.
    return {'restored_or_equal':len(data['rows']),'backup_sha256':hashlib.sha256(raw).hexdigest()}
