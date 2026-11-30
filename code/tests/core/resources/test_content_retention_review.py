"""F4 review: consumer-owned pins and explicit rolling installation, real PG."""
import copy
import json
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from threading import Event
import time
import psycopg
import pytest
from management_common.portal.database import portal_database_url
from management_portal.resources.content_changes import ContentChangeStore
from management_portal.resources.content_change_storage import LAYOUT
from management_portal.resources import content_retention as policy
from management_portal.resources.registry_relocation import name
from tests.support.knowledge_versioning_test_support import ACTOR, KNOWLEDGE_ID, version_case
from tests.support.feature_storage_installation_support import database_environment
from knowledge_board_lan import knowledge_versions,knowledge_backend as backend


def pins(store):
    with psycopg.connect(store.database.dsn) as c:
        return [tuple(r) for r in c.execute(f'SELECT change_id,reason FROM {policy.tables()[1]} ORDER BY change_id').fetchall()]


def payload(changes,damaged):
    return {'text':damaged,'expected_version':1,'version_recovery_change_ids':[r['change_id'] for r in changes]}


def test_lookup_preserves_missing_order_and_duplicate_contract_without_pins(version_case):
    _,_,_,store,_,changes=version_case
    a,b=[r['change_id'] for r in changes]
    assert [r['change_id'] for r in store.for_changes([b,'0'*32,a,b])]==[b,a,b]
    assert store.for_changes(['0'*32])==[]
    assert pins(store)==[]


@pytest.mark.parametrize('field',['path','address','actor'])
def test_wrong_scope_keeps_original_error_and_no_file_or_pin(version_case,field):
    primary,_,damaged,store,service,changes=version_case
    corrupt=copy.deepcopy(changes[0]);corrupt[field]='wrong-scope'
    with LAYOUT.connection(store.database) as (c,table):
        c.execute(f'UPDATE {table} SET payload=%s WHERE change_id=%s',(json.dumps(corrupt),corrupt['change_id']))
    with pytest.raises(ValueError,match='different scope or order'):
        service.update(KNOWLEDGE_ID,payload(changes,damaged),actor=ACTOR)
    assert primary.read_text()==damaged and pins(store)==[]


def test_validated_pins_commit_before_file_operation_even_if_write_fails(version_case,monkeypatch):
    primary,_,damaged,store,service,changes=version_case
    expected=[(r['change_id'],'knowledge-recovery') for r in changes]
    def fail_write(*args):
        # A separate committed connection observes pins BEFORE any filesystem mutation.
        assert pins(store)==expected
        raise OSError('synthetic file failure')
    monkeypatch.setattr(backend,'_write_text_atomic',fail_write)
    with pytest.raises(OSError,match='synthetic file failure'):
        service.update(KNOWLEDGE_ID,payload(changes,damaged),actor=ACTOR)
    assert primary.read_text()==damaged and pins(store)==expected


def make_eligible(store,changes):
    ids=[r['change_id'] for r in changes]
    probe=lambda _:{'status':'completed','request':{'agent_id':ACTOR}}
    policy.acknowledge(store,'execution-original',ACTOR,ids,'card',probe)
    with store.database.connect() as c:
        # Exercise the race even for a synthetic pre-classification version chain.
        c.execute(f"UPDATE {policy.tables()[0]} SET protected_version=false, recorded_at=now()-interval '9 days',committed_at=now()-interval '9 days'")
    return probe


def test_validated_consumer_locks_before_reclaim_and_pins_atomically(version_case,tmp_path,monkeypatch,record_property):
    primary,_,damaged,store,service,changes=version_case
    probe=make_eligible(store,changes)
    original=knowledge_versions._validate_recovery_chain
    independent=copy_context() # capture BEFORE the recovery owner transaction
    def validate(*args):
        result=original(*args)
        assert pins(store)==[] # nothing persisted until the FULL chain validates
        with ThreadPoolExecutor() as pool:
            reclaimed=pool.submit(independent.run,lambda:policy.reclaim(store,probe=probe,backup_path=tmp_path/'skip.json',writers_upgraded=True)).result(timeout=4)
        assert reclaimed['deleted']==0
        record_property('concurrent_reclaim',json.dumps(reclaimed))
        return result
    monkeypatch.setattr(knowledge_versions,'_validate_recovery_chain',validate)
    result=service.update(KNOWLEDGE_ID,payload(changes,damaged),actor=ACTOR)
    assert result['version']['number']==15
    assert len(pins(store))==2
    record_property('committed_pins',json.dumps(pins(store)))


def test_reclaim_first_recovery_rejects_missing_without_file_change_then_restore(version_case,tmp_path,monkeypatch):
    primary,_,damaged,store,service,changes=version_case
    probe=make_eligible(store,changes)
    acquired=Event();attempt=Event();original=policy._archive
    def archive(path,rows):
        acquired.set();assert attempt.wait(3)
        return original(path,rows)
    monkeypatch.setattr(policy,'_archive',archive)
    def recover():
        assert acquired.wait(3);attempt.set()
        return service.update(KNOWLEDGE_ID,payload(changes,damaged),actor=ACTOR)
    with ThreadPoolExecutor() as pool:
        future=pool.submit(copy_context().run,recover)
        assert policy.reclaim(store,probe=probe,backup_path=tmp_path/'deleted.json',writers_upgraded=True)['deleted']==2
        with pytest.raises(ValueError,match='Knowledge version recovery evidence is missing'):
            future.result(timeout=5)
    assert primary.read_text()==damaged and pins(store)==[]
    policy.restore(store,tmp_path/'deleted.json')
    assert service.update(KNOWLEDGE_ID,payload(changes,damaged),actor=ACTOR)['version']['number']==15
    before=pins(store)
    policy.restore(store,tmp_path/'deleted.json') # equal originals, no overwrite/unpin
    assert pins(store)==before


@pytest.mark.parametrize('legacy',[False,True])
def test_explicit_install_first_append_and_mixed_legacy_writer(database_environment,legacy):
    store=ContentChangeStore();dsn=portal_database_url();old,new=LAYOUT.schemas
    with pytest.raises((psycopg.errors.UndefinedTable,RuntimeError)):
        store.append('e','a',{'change_id':'before-install'})
    before=None
    if legacy:
        with psycopg.connect(dsn) as c:
            c.execute(f'CREATE SCHEMA {name(old,"x").rsplit(".",1)[0]}')
            c.execute(f'CREATE TABLE {name(old,"content_changes")} ({LAYOUT.definition})')
            c.execute(f'INSERT INTO {name(old,"content_changes")}(change_id,execution_id,actor,payload) VALUES(%s,%s,%s,%s)',('old','e','a','{}'))
            before=c.execute('SELECT %s::regclass::oid,pg_get_serial_sequence(%s,%s)::regclass::oid',(name(old,'content_changes'),name(old,'content_changes'),'ordinal')).fetchone()
    store.install()
    document={'change_id':'first','before':'original','after':'new'}
    store.append('e','a',document) # opaque historical append contract must still work
    assert store.for_changes(['first'])[0]['change']==document
    assert pins(store)==[]
    with LAYOUT.connection(store.database) as (c,table):
        assert c.execute('SELECT count(*) FROM pg_indexes WHERE schemaname=ANY(%s) AND indexname IN (%s,%s)',([old,new],'content_recovery_ids','content_changes_execution')).fetchone()[0]==0
        assert c.execute(f'SELECT protected_version FROM {policy.tables()[0]} WHERE change_id=%s',('first',)).fetchone()[0] is True
        after=c.execute('SELECT %s::regclass::oid,pg_get_serial_sequence(%s,%s)::regclass::oid',(table,table,'ordinal')).fetchone()
        if before:assert tuple(after)==tuple(before)
    # Old writer holds RowExclusive: re-install must not scan the content table
    # with a Share lock, or wait for this uncommitted append.
    with psycopg.connect(dsn) as writer:
        writer.execute(f'INSERT INTO {table}(change_id,execution_id,actor,payload) VALUES(%s,%s,%s,%s)',('rolling-old','e','a','{}'))
        with ThreadPoolExecutor() as pool:
            pool.submit(copy_context().run,store.install).result(timeout=4)
    assert store.for_changes(['rolling-old'])
    with store.database.connect() as c:
        assert c.execute(f'SELECT count(*) FROM {policy.tables()[0]} WHERE change_id=%s',('rolling-old',)).fetchone()[0]==0
    result=policy.prepare_recovery_index()
    assert result['valid'] and len(result['indexes'])==2
    store.append('e','a',{'change_id':'after-index'})
    assert store.for_changes(['after-index'])


def test_explicit_concurrent_index_allows_new_writes(database_environment, monkeypatch, record_property):
    store = ContentChangeStore()
    store.install()
    dsn = portal_database_url()
    connect = psycopg.connect
    waiting = Event()

    # Only the maintenance session reports its server-side lock waits.
    builder_dsn = psycopg.conninfo.make_conninfo(
        dsn, options="-c log_lock_waits=on -c deadlock_timeout=50ms -c client_min_messages=log"
    )
    from management_common.portal import database as portal_db
    monkeypatch.setattr(portal_db, "portal_database_url", lambda: builder_dsn)

    def connect_with_wait_notice(conninfo="", **kwargs):
        connection = connect(conninfo, **kwargs)
        if conninfo == builder_dsn:
            def on_notice(diagnostic):
                if "still waiting for" in diagnostic.message_primary:
                    waiting.set()
            connection.add_notice_handler(on_notice)
        return connection

    monkeypatch.setattr(psycopg, "connect", connect_with_wait_notice)
    with connect(dsn) as writer, connect(dsn, autocommit=True) as observer:
        table = LAYOUT.address(writer)
        writer.execute(
            f"INSERT INTO {table}(change_id,execution_id,actor,payload) VALUES(%s,%s,%s,%s)",
            ("held", "e", "a", "{}"),
        )
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(copy_context().run, policy.prepare_recovery_index)
            try:
                assert waiting.wait(timeout=4), "PostgreSQL did not report a builder lock wait"
                race = observer.execute(
                    """SELECT pid, phase, pg_blocking_pids(pid) FROM pg_stat_progress_create_index
                       WHERE relid = %s::regclass AND command = 'CREATE INDEX CONCURRENTLY'
                         AND %s = ANY(pg_blocking_pids(pid))""",
                    (table, writer.info.backend_pid),
                ).fetchone()
                assert race and race[1] == "waiting for writers before build"
                record_property("index_writer_wait", json.dumps(race))
                store.append("e", "a", {"change_id": "during-index"})
                assert store.for_changes(["during-index"])
            finally:
                writer.commit()
            assert future.result(timeout=8)["valid"]
    assert [row["change_id"] for row in store.for_changes(["held", "during-index"])] == [
        "held", "during-index"
    ]


def test_first_metadata_install_during_old_write_is_bounded_and_retryable(database_environment,record_property):
    store=ContentChangeStore();dsn=portal_database_url();old,new=LAYOUT.schemas
    table=name(old,'content_changes')
    with psycopg.connect(dsn) as c:
        c.execute(psycopg.sql.SQL('CREATE SCHEMA {}').format(psycopg.sql.Identifier(old)))
        c.execute(f'CREATE TABLE {table} ({LAYOUT.definition})')
    with psycopg.connect(dsn) as writer:
        writer.execute(f'INSERT INTO {table}(change_id,execution_id,actor,payload) VALUES(%s,%s,%s,%s)',('rolling','e','a','{}'))
        started=time.monotonic()
        with ThreadPoolExecutor() as pool:
            future=pool.submit(copy_context().run,store.install)
            with pytest.raises(psycopg.errors.LockNotAvailable):future.result(timeout=6)
        elapsed=time.monotonic()-started
        assert elapsed<5
        with psycopg.connect(dsn) as c:
            assert c.execute('SELECT to_regclass(%s),to_regclass(%s)',policy.tables()).fetchone()==(None,None)
        # The old owner remains free to continue its own transaction.
        writer.execute(f'INSERT INTO {table}(change_id,execution_id,actor,payload) VALUES(%s,%s,%s,%s)',('continued','e','a','{}'))
    # A new ordinary writer does not run hidden DDL or leave a partial append.
    with pytest.raises(psycopg.errors.UndefinedTable):
        store.append('e','a',{'change_id':'too-early'})
    assert store.for_changes(['too-early'])==[]
    store.install()
    store.append('e','a',{'change_id':'after-explicit-install'})
    rows=[r['change_id'] for r in store.for_changes(['rolling','continued','after-explicit-install'])]
    assert rows==['rolling','continued','after-explicit-install']
    record_property('bounded_install_seconds',str(elapsed))
    record_property('retained_and_new_rows',json.dumps(rows))
