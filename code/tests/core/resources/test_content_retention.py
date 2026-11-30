"""F4 bounded retention, with real isolated PostgreSQL transactions.
:module: resource.service
:design: decision_3ece26686464
"""
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
import json
import psycopg
import pytest
from management_common.portal.database import portal_database_url
from management_portal.resources.content_changes import ContentChangeStore
from management_portal.resources.content_change_storage import LAYOUT
from management_portal.resources import content_retention as policy

ACTOR='resident_0123456789ab'


@pytest.fixture
def store():
    result=ContentChangeStore();result.install();return result


def pin(store,ids):return store.protect_validated_recovery(ids,lambda rows:rows)


def probe(identity):return {'status':'completed','request':{'agent_id':ACTOR}}


def add(store,*,version=None,refs=None):
    identity=uuid4().hex
    payload={'change_id':identity,'resource_id':'skill_example','execution_id':'e','actor':ACTOR,
             'address':'skill_example/file/main.txt','path':'/synthetic/main.txt',
             'created_at':datetime.now(timezone.utc).isoformat(),
             'before':{'text':'a','sha256':'a','version':version or {}},
             'after':{'text':'b','sha256':'b','version':version or {}}}
    if refs:payload['version_recovery_change_ids']=refs
    store.append('e',ACTOR,payload)
    return identity


def acknowledge(store,ids):return policy.acknowledge(store,'e',ACTOR,ids,'msg_card',probe)


def age(ids):
    state,_=policy.tables()
    with psycopg.connect(portal_database_url()) as c:
        c.execute(f"UPDATE {state} SET recorded_at=now()-interval '9 days',committed_at=CASE WHEN committed_at IS NOT NULL THEN now()-interval '9 days' END WHERE change_id=ANY(%s)",(ids,))


def eligible(store):return [r['change_id'] for r in policy.candidates(store,probe=probe)['eligible']]


def test_each_independent_protection_and_readonly_candidates(store,tmp_path):
    expired=add(store);pending=add(store);retry=add(store);versioned=add(store,version={'number':5});referenced=add(store);pinned=add(store)
    acknowledge(store,[expired,retry,versioned,referenced,pinned]);age([expired,pending,versioned,referenced,pinned])
    add(store,refs=[referenced]);pin(store,[pinned])
    assert eligible(store)==[expired]
    assert not policy.candidates(store,probe=lambda _: {'status':'running'})['eligible']
    with pytest.raises(ValueError,match='seven'):policy.candidates(store,days=1,probe=probe)
    with pytest.raises(ValueError,match='rollout'):policy.reclaim(store,probe=probe,backup_path=tmp_path/'no.dump')
    assert expired in eligible(store)
    result=policy.reclaim(store,probe=probe,backup_path=tmp_path/'backup.json',writers_upgraded=True)
    assert result['change_ids']==[expired]
    assert len(store.for_execution('e',ACTOR))==6
    policy.restore(store,tmp_path/'backup.json')
    assert len(store.for_execution('e',ACTOR))==7
    assert eligible(store)==[] # restore starts protected, with no stale acknowledgement


def test_legacy_rows_and_terminal_actor_confirmation_fail_closed(store):
    with LAYOUT.connection(store.database) as (c,table):
        c.execute(f"INSERT INTO {table}(change_id,execution_id,actor,payload) VALUES('legacy','e',%s,'{{}}')",(ACTOR,))
    current=add(store)
    with pytest.raises(ValueError):policy.acknowledge(store,'e',ACTOR,[current],'m',lambda _: {'status':'running'})
    with pytest.raises(ValueError):policy.acknowledge(store,'e','other',[current],'m',probe)
    assert eligible(store)==[]


def test_pin_added_after_preview_wins(store,tmp_path):
    identity=add(store);acknowledge(store,[identity]);age([identity])
    def concurrent_probe(execution):
        # Another real connection commits a reference after candidate discovery.
        pin(store,[identity]);return probe(execution)
    result=policy.reclaim(store,probe=concurrent_probe,backup_path=tmp_path/'empty.json',writers_upgraded=True)
    assert result['deleted']==0
    assert store.for_changes([identity])[0]['change_id']==identity


def test_inflight_reference_key_share_blocks_reclaim(store,tmp_path):
    identity=add(store);acknowledge(store,[identity]);age([identity])
    with psycopg.connect(portal_database_url()) as c:
        policy.protect_references(c,LAYOUT.address(c),[identity],'inflight-recovery')
        result=policy.reclaim(store,probe=probe,backup_path=tmp_path/'held.json',writers_upgraded=True)
        assert result['deleted']==0
        c.rollback()
    assert eligible(store)==[identity]


def test_late_reference_cannot_outlive_deleted_evidence(store,tmp_path,monkeypatch):
    identity=add(store);acknowledge(store,[identity]);age([identity])
    locked=Event();started=Event();original=policy._archive
    def archive(path,rows):
        locked.set();assert started.wait(3)
        return original(path,rows)
    monkeypatch.setattr(policy,'_archive',archive)
    def reference():
        assert locked.wait(3);started.set()
        return pin(store,[identity])
    with ThreadPoolExecutor() as pool:
        pending=pool.submit(reference)
        assert policy.reclaim(store,probe=probe,backup_path=tmp_path/'late.json',writers_upgraded=True)['deleted']==1
        with pytest.raises(ValueError,match='missing'):pending.result(timeout=3)
    policy.restore(store,tmp_path/'late.json')
    assert store.for_changes([identity])


def test_backup_failure_and_transaction_failure_preserve_history(store,tmp_path,monkeypatch):
    identity=add(store);acknowledge(store,[identity]);age([identity])
    existing=tmp_path/'existing.json';existing.write_text('untouched')
    with pytest.raises(FileExistsError):policy.reclaim(store,probe=probe,backup_path=existing,writers_upgraded=True)
    assert existing.read_text()=='untouched' and eligible(store)==[identity]
    with psycopg.connect(portal_database_url()) as c:
        table=LAYOUT.address(c)
        c.execute("CREATE FUNCTION pg_temp.reject_delete() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'fixture'; END $$")
        # A persistent trigger cannot use a temp function; create it in the owner schema.
        schema=LAYOUT.schemas[1]
        c.execute(f"CREATE FUNCTION {schema}.reject_content_delete() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'fixture'; END $$")
        c.execute(f'CREATE TRIGGER reject_retention BEFORE DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION {schema}.reject_content_delete()')
    try:
        with pytest.raises(psycopg.errors.RaiseException):policy.reclaim(store,probe=probe,backup_path=tmp_path/'rolled-back.json',writers_upgraded=True)
        assert eligible(store)==[identity]
    finally:
        with psycopg.connect(portal_database_url()) as c:
            c.execute(f'DROP TRIGGER reject_retention ON {LAYOUT.address(c)}');c.execute(f'DROP FUNCTION {schema}.reject_content_delete()')


def test_bound_and_restore_conflict_atomic(store,tmp_path):
    identities=[add(store) for _ in range(3)];acknowledge(store,identities);age(identities)
    path=tmp_path/'bounded.json'
    assert policy.reclaim(store,probe=probe,backup_path=path,writers_upgraded=True,limit=2)['deleted']==2
    backup=json.loads(path.read_text());backup['rows'][1]['ordinal']=backup['rows'][0]['ordinal']
    bad=tmp_path/'conflict.json';bad.write_text(json.dumps(backup))
    with pytest.raises(psycopg.errors.UniqueViolation):policy.restore(store,bad)
    assert len(store.for_execution('e',ACTOR))==1
    policy.restore(store,path)
    assert len(store.for_execution('e',ACTOR))==3


def test_card_confirmation_requires_committed_message_and_artifact(store,monkeypatch):
    from management_common.resource.turn_artifacts import segment_id
    from management_portal.society_service.resident import resource_changes
    identity=add(store)
    segment=segment_id('e',ACTOR);message='msg_'+segment.removeprefix('segment_')
    schema=LAYOUT.schemas[1]
    with psycopg.connect(portal_database_url()) as c:
        c.execute(f'CREATE TABLE {schema}.f4_test_consumer(kind text PRIMARY KEY,payload jsonb)')
    def read(kind):
        with psycopg.connect(portal_database_url()) as c:
            row=c.execute(f'SELECT payload FROM {schema}.f4_test_consumer WHERE kind=%s',(kind,)).fetchone()
            return row[0] if row else None
    repository=SimpleNamespace(message=lambda *_:read('message'),agent_data=SimpleNamespace(operation_record=lambda _:read('artifact')))
    def commit_receipt(execution,actor,message_id,ids):return policy.acknowledge(store,execution,actor,ids,message_id,probe)
    monkeypatch.setattr(resource_changes,'get_resource_service',lambda:SimpleNamespace(content_changes_committed=commit_receipt))
    part={'type':'resource_changes','segment_id':segment,'execution_id':'e','changes':[{'change_id':identity}]}
    data={'message_id':message,'execution_id':'e','content_parts':[part]}
    with psycopg.connect(portal_database_url()) as writer:
        writer.execute(f'INSERT INTO {schema}.f4_test_consumer VALUES(%s,%s)',('message',json.dumps(data)))
        # Intent/another connection's uncommitted append cannot release receipts.
        resource_changes.confirm_committed(repository,ACTOR,'e',[data])
        writer.rollback()
    with psycopg.connect(portal_database_url()) as c:
        c.execute(f'INSERT INTO {schema}.f4_test_consumer VALUES(%s,%s)',('artifact',json.dumps({'content':part})))
    resource_changes.confirm_committed(repository,ACTOR,'e',[])
    age([identity]);assert eligible(store)==[]
    with psycopg.connect(portal_database_url()) as c:c.execute(f'INSERT INTO {schema}.f4_test_consumer VALUES(%s,%s)',('message',json.dumps(data)))
    resource_changes.confirm_committed(repository,ACTOR,'e',[data]);age([identity])
    assert eligible(store)==[identity]
    # Idempotent retry does not move the grace start or manufacture extra rows.
    resource_changes.confirm_committed(repository,ACTOR,'e',[data]);assert eligible(store)==[identity]


def test_authenticated_society_only_and_owner_acknowledgement(store,monkeypatch):
    from management_portal.resources.server import ResourceServiceServer
    from management_portal.resources.service import ResourceService
    from management_portal.resources import service_ports
    server=object.__new__(ResourceServiceServer)
    server.service=object.__new__(ResourceService)
    monkeypatch.setattr(service_ports,'service_ports',lambda:SimpleNamespace(execution_status=lambda x,**kw:probe(x)))
    identity=add(store)
    params={'execution_id':'e','resident_id':ACTOR,'message_id':'msg_card','change_ids':[identity]}
    with pytest.raises(PermissionError):server.dispatch('resource.content_changes.committed',params,actor=ACTOR)
    with pytest.raises(PermissionError):server.dispatch('resource.content_changes.committed',params,actor='')
    assert server.dispatch('resource.content_changes.committed',params,actor='society-service')['confirmed']==1
    age([identity]);assert eligible(store)==[identity]


def test_ack_retry_boundaries_and_unavailable_owner(store):
    identity=add(store);acknowledge(store,[identity])
    def unavailable(_):raise ConnectionError('owner unavailable')
    assert eligible(store)==[]
    age([identity])
    with pytest.raises(ConnectionError):policy.candidates(store,probe=unavailable)
    assert eligible(store)==[identity]
    with pytest.raises(ValueError):policy.acknowledge(store,'e',ACTOR,[identity,uuid4().hex],'m',probe)
    assert eligible(store)==[identity]


def test_restore_equal_backup_reprotects_and_legacy_ack_is_honest(store,tmp_path):
    identity=add(store);acknowledge(store,[identity]);age([identity])
    with LAYOUT.connection(store.database) as (c,table):
        row=c.execute(f'SELECT ordinal,change_id,execution_id,actor,payload FROM {table} WHERE change_id=%s',(identity,)).fetchone()
    path=tmp_path/'before-delete.json';policy._archive(path,[policy._row(row)])
    policy.restore(store,path) # deletion might have rolled back after durable backup
    assert eligible(store)==[]
    with LAYOUT.connection(store.database) as (c,table):
        c.execute(f'INSERT INTO {table}(change_id,execution_id,actor,payload) VALUES(%s,%s,%s,%s)',('legacy-ack','e',ACTOR,'{}'))
    assert acknowledge(store,['legacy-ack'])=={'confirmed':0,'protected_legacy':1}


def test_cli_is_readonly_by_default_and_backup_restore_is_explicit(store,tmp_path,monkeypatch,capsys):
    from scripts import retain_content_changes as cli
    from management_portal.execution import service as execution
    identity=add(store);acknowledge(store,[identity]);age([identity])
    monkeypatch.setattr(execution,'get_execution_service',lambda:SimpleNamespace(status=lambda x,**kw:probe(x)))
    import sys
    monkeypatch.setattr(sys,'argv',['retain_content_changes'])
    cli.main();assert json.loads(capsys.readouterr().out)['eligible'][0]['change_id']==identity
    assert len(store.for_execution('e',ACTOR))==1
    backup=tmp_path/'cli.json'
    monkeypatch.setattr(sys,'argv',['retain_content_changes','--apply','--writers-upgraded','--backup',str(backup),'--limit','1'])
    cli.main();assert json.loads(capsys.readouterr().out)['deleted']==1
    monkeypatch.setattr(sys,'argv',['retain_content_changes','--restore',str(backup)])
    cli.main();assert json.loads(capsys.readouterr().out)['restored_or_equal']==1
    assert eligible(store)==[]


def test_truncated_card_does_not_release_source(store,monkeypatch):
    from management_common.resource.turn_artifacts import segment_id
    from management_portal.society_service.resident import resource_changes
    identity=add(store);segment=segment_id('e',ACTOR)
    message='msg_'+segment.removeprefix('segment_')
    part={'type':'resource_changes','segment_id':segment,'execution_id':'e',
          'diff_truncated':True,'changes':[{'change_id':identity}]}
    data={'message_id':message,'execution_id':'e','content_parts':[part]}
    repository=SimpleNamespace(message=lambda *_:data,
        agent_data=SimpleNamespace(operation_record=lambda _:{'content':part}))
    monkeypatch.setattr(resource_changes,'get_resource_service',lambda:SimpleNamespace(
        content_changes_committed=lambda e,a,m,ids:policy.acknowledge(store,e,a,ids,m,probe)))
    resource_changes.confirm_committed(repository,ACTOR,'e',[data]);age([identity])
    assert eligible(store)==[]
    state,_=policy.tables()
    with psycopg.connect(portal_database_url()) as c:
        assert c.execute(f'SELECT committed_at FROM {state} WHERE change_id=%s',(identity,)).fetchone()==(None,)


def test_distribution_does_not_export_retention_or_pin_history(store,monkeypatch):
    from management_portal.distribution import database as exporter
    from management_common.postgres import configuration as pgconfig
    from tests.core.management_common.postgres_test_database import _binary, _postgres_environment
    identity=add(store);acknowledge(store,[identity]);pin(store,[identity])
    monkeypatch.setattr(pgconfig,'postgres_settings',lambda:{'bin':str(_binary('pg_dump').parent),
        'lib':_postgres_environment()['LD_LIBRARY_PATH'].split(':')[0]})
    names=('content_change_retention','content_change_pins')
    with exporter.read_snapshot() as snap:
        selected={('resource_registry',name):snap.rows('resource_registry',name) for name in names}
        assert all(selected.values())
        archive=[{'source_schema':s,'source_table':t,'row':row}
                 for (s,t),rows in selected.items() for row in rows]
        script=snap.dump(selected,frozen_history=archive)
    assert identity not in script
    target='f4_export_'+uuid4().hex
    with psycopg.connect(portal_database_url(),autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE {target}')
        try:
            with psycopg.connect(psycopg.conninfo.make_conninfo(portal_database_url(),dbname=target)) as c:
                c.execute(script)
                for name in (*names,'content_changes'):
                    assert c.execute(f'SELECT count(*) FROM resource_registry.{name}').fetchone()==(0,)
                assert c.execute('SELECT count(*) FROM distribution_history.records').fetchone()==(0,)
        finally:admin.execute(f'DROP DATABASE {target}')
    assert store.for_changes([identity])[0]['change_id']==identity
