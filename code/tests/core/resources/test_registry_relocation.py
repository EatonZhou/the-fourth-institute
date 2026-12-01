"""Isolated PostgreSQL evidence for Resource schema relocation, no live database.

:design: decision_355ed742bca5
:module: resource.service
"""
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from uuid import uuid4
import psycopg
from psycopg import sql
from psycopg.rows import dict_row
import pytest
from management_common.portal.database import portal_database_url, portal_database
from management_portal.resources import registry_relocation as rr
from management_portal.resources.content_changes import ContentChangeStore
from management_portal.resources.resource_types import ResourceTypeStateStore,ResourceTypeError
from tests.core.management_common.postgres_test_database import _binary,_postgres_environment


def get_layout(kind):
    from importlib import import_module
    module='content_change_storage' if kind=='content' else 'resource_type_storage'
    return import_module('management_portal.resources.'+module).LAYOUT


@pytest.fixture(params=['content','types'])
def storage(request,monkeypatch):
    layout=get_layout(request.param)
    prefix='merge_'+uuid4().hex[:12]
    old,new=prefix+'_old',prefix+'_new'
    monkeypatch.setattr(rr,'_database_schema',lambda s: new if s=='resource_registry' else old)
    # Test objects override connection only; all store business methods are real.
    store=ContentChangeStore() if layout.alias else ResourceTypeStateStore()
    from management_common.postgres.database import PostgresDatabase
    store.database=PostgresDatabase(portal_database_url(),schema=new,transaction_owner=layout.legacy)
    with psycopg.connect(portal_database_url()) as c:
        c.execute(f'CREATE SCHEMA {old}')
        c.execute(f'CREATE SCHEMA {new}')
        c.execute(f'CREATE TABLE {old}.{layout.source} ({layout.definition})')
    yield layout,store,old,new
    store.database.close()
    with psycopg.connect(portal_database_url()) as c:
        c.execute(f'DROP SCHEMA {old} CASCADE');c.execute(f'DROP SCHEMA {new} CASCADE')


@pytest.fixture
def installed_storage(storage):
    layout, store, _, _ = storage
    if layout.alias:
        store.install()
    return storage


def fill(layout,store,n=1):
    if layout.alias:store.append('execution-a','alice',{'change_id':f'c{n}','text':f'private-{n}'})
    else:store.update('paper',bool(n%2),n-1,'alice')


def read(layout,store):
    return store.for_execution('execution-a','alice') if layout.alias else store.rows()


def test_identity_current_old_install_and_rollback(storage):
    layout,store,old,new=storage
    store.install();fill(layout,store)
    before=read(layout,store)
    with psycopg.connect(portal_database_url()) as c:
        initial=layout.inspect(c)
        assert initial['state']=='legacy'
        with pytest.raises(RuntimeError,match='Confirm'):layout.move(c)
        c.rollback()
        after=layout.move(c,retired=True)
        assert initial['table_oid']==after['table_oid']
        assert initial['sequence_oid']==after['sequence_oid']
    store.install();assert read(layout,store)==before
    fill(layout,store,2)
    with psycopg.connect(portal_database_url()) as c:
        back=layout.move(c,rollback=True)
        assert back['table_oid']==initial['table_oid']
        assert back['sequence_oid']==initial['sequence_oid']
    assert read(layout,store)!=before
    assert back['state']=='legacy'
    if layout.alias:
        assert [v['change_id'] for v in read(layout,store)]==['c1','c2']
        assert store.for_execution('execution-a','bob')==[]
        assert [v['change_id'] for v in store.for_changes(['c2','c1'])]==['c2','c1']
    else:assert store.rows()['paper']['version']==2


def test_fresh_install_no_legacy_table(storage):
    layout,store,old,new=storage
    with psycopg.connect(portal_database_url()) as c:c.execute(f'DROP TABLE {old}.{layout.source}')
    store.install();fill(layout,store)
    with psycopg.connect(portal_database_url()) as c:
        assert layout.inspect(c)['state']=='current'
        assert rr.relation(c,old,layout.source) is None


def test_two_connection_cas_old_lock_and_new_layout(storage):
    layout,store,old,new=storage
    if layout.alias:pytest.skip('CAS belongs to type state')
    fill(layout,store)
    # The original writer takes current_schema()+kind. The compatible owner must wait.
    with psycopg.connect(portal_database_url()) as legacy:
        legacy.execute(f'SET search_path={old}')
        legacy.execute("SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || 'paper',0))")
        started=Event()
        def concurrent():
            started.set()
            return store.update('paper',False,1,'bob')
        with ThreadPoolExecutor() as pool:
            future=pool.submit(concurrent);assert started.wait(2)
            legacy.execute(f"UPDATE {old}.state SET version=2,updated_by='old' WHERE type='paper'")
            legacy.commit()
            with pytest.raises(ResourceTypeError):future.result(timeout=5)
    with psycopg.connect(portal_database_url()) as c:layout.move(c,retired=True)
    barrier=Barrier(2)
    def race(actor):
        barrier.wait()
        try:return store.update('paper',True,2,actor)['version']
        except ResourceTypeError:return 'conflict'
    with ThreadPoolExecutor() as pool:results=list(pool.map(race,['a','b']))
    assert sorted(map(str,results))==['3','conflict']


def test_content_old_prepared_connection_and_invoker_privileges(installed_storage):
    layout,store,old,new=installed_storage
    if not layout.alias:pytest.skip('Old SQL bridge belongs to content')
    role='reader_'+uuid4().hex[:12]
    with psycopg.connect(portal_database_url()) as c:
        c.execute(f'CREATE ROLE {role}');c.execute(f'GRANT USAGE ON SCHEMA {old},{new} TO {role}')
        c.execute(f'GRANT SELECT ON {old}.content_changes TO {role}')
    try:
        with psycopg.connect(portal_database_url(),autocommit=True,prepare_threshold=0) as legacy:
            statement=f'INSERT INTO {old}.content_changes(change_id,execution_id,actor,payload) VALUES(%s,%s,%s,%s)'
            legacy.execute(statement,('old1','execution-a','alice','{"change_id":"old1"}'))
            with psycopg.connect(portal_database_url()) as c:layout.move(c,retired=True)
            legacy.execute(statement,('old2','execution-a','alice','{"change_id":"old2"}'))
            fill(layout,store,3)
            assert len(read(layout,store))==3
        with psycopg.connect(portal_database_url()) as c:
            c.execute(f'SET ROLE {role}')
            assert c.execute(f'SELECT count(*) FROM {old}.content_changes').fetchone()[0]==3
            assert c.execute(f'SELECT count(*) FROM {new}.content_changes').fetchone()[0]==3
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                c.execute(f'DELETE FROM {old}.content_changes')
    finally:
        with psycopg.connect(portal_database_url()) as c:c.execute(f'DROP OWNED BY {role}');c.execute(f'DROP ROLE {role}')


def test_busy_transaction_aborts_only_migration(installed_storage):
    layout,store,old,new=installed_storage
    fill(layout,store)
    with psycopg.connect(portal_database_url()) as busy:
        busy.execute(f'SELECT * FROM {old}.{layout.source}')
        with pytest.raises(psycopg.errors.LockNotAvailable):
            with psycopg.connect(portal_database_url()) as c:layout.move(c,retired=True)
        assert busy.execute(f'SELECT count(*) FROM {old}.{layout.source}').fetchone()[0]==1
    fill(layout,store,2)
    with psycopg.connect(portal_database_url()) as c:assert layout.inspect(c)['state']=='legacy'


@pytest.mark.parametrize('phase',['legacy','current'])
def test_raw_dump_restore_layout_and_new_writes(installed_storage,tmp_path,phase):
    layout,store,old,new=installed_storage
    fill(layout,store)
    if phase=='current':
        with psycopg.connect(portal_database_url()) as c:layout.move(c,retired=True)
    with psycopg.connect(portal_database_url()) as c:
        before=c.execute(f'SELECT * FROM {layout.address(c)}').fetchall()
    dump=tmp_path/'original.dump'
    subprocess.run([str(_binary('pg_dump')),'--dbname',portal_database_url(),'-Fc','-n',old,'-n',new,'-f',str(dump)],env=_postgres_environment(),check=True,capture_output=True)
    dbname='restore_'+uuid4().hex
    with psycopg.connect(portal_database_url(),autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE {dbname}')
        try:
            dsn=psycopg.conninfo.make_conninfo(portal_database_url(),dbname=dbname)
            subprocess.run([str(_binary('pg_restore')),'--dbname',dsn,str(dump)],env=_postgres_environment(),check=True,capture_output=True)
            with psycopg.connect(dsn) as c:
                assert c.execute(f'SELECT * FROM {layout.address(c)}').fetchall()==before
                layout.move(c,retired=True)
                if layout.alias:
                    row=c.execute(f"INSERT INTO {layout.address(c)}(change_id,execution_id,actor,payload) VALUES('restore','e','a','{{}}') RETURNING ordinal").fetchone()
                    assert row[0]>before[0][0]
                else:
                    assert c.execute(f'SELECT version FROM {layout.address(c)}').fetchone()[0]==1
                layout.move(c,rollback=True)
        finally:admin.execute(f'DROP DATABASE {dbname}')


def test_preserve_commit_owner_during_other_resource_rollback(installed_storage):
    layout,store,old,new=installed_storage
    from management_common.postgres.database import PostgresDatabase
    other=PostgresDatabase(portal_database_url(),schema=new)
    try:
        with pytest.raises(ValueError):
            with other.transaction():
                fill(layout,store)
                raise ValueError('outer operation failed')
        assert read(layout,store)
    finally:other.close()


def test_conflicting_target_rejected_without_merge(storage):
    layout,store,old,new=storage
    with psycopg.connect(portal_database_url()) as c:
        c.execute(f'CREATE TABLE {new}.{layout.target}(other text)')
    with pytest.raises(RuntimeError,match='conflicting'):
        with psycopg.connect(portal_database_url()) as c:layout.move(c,retired=True)


@pytest.mark.parametrize('kind',['content','types'])
def test_cli_preflight_apply_readback_rollback(tmp_path,monkeypatch,kind):
    from management_common.runtime_configuration import configuration
    from management_common.portal.database import _database_schema
    # Isolated suite namespace is propagated explicitly to the child process.
    env={**os.environ,'PORTAL_DATABASE_URL':portal_database_url(),
         'PORTAL_POSTGRES_TEST_DSN':portal_database_url(),
         'PORTAL_DATABASE_NAMESPACE':configuration().database_namespace}
    for choice,layout in [('content-changes' if kind=='content' else 'resource-types',get_layout(kind))]:
        old,new=layout.schemas
        with psycopg.connect(portal_database_url()) as c:
            c.execute(f'CREATE SCHEMA IF NOT EXISTS {old}')
            c.execute(f'CREATE SCHEMA IF NOT EXISTS {new}')
            c.execute(f'DROP TABLE IF EXISTS {new}.{layout.target} CASCADE')
            c.execute(f'CREATE TABLE {old}.{layout.source} ({layout.definition})')
        bootstrap="import os; from management_common.runtime_configuration import RuntimeConfiguration,bind_configuration; bind_configuration(RuntimeConfiguration(database_url=os.environ['PORTAL_POSTGRES_TEST_DSN'],database_namespace=os.environ['PORTAL_DATABASE_NAMESPACE'])); from scripts.relocate_resource_store import main; main()"
        base=[sys.executable,'-B','-c',bootstrap,'--store',choice]
        def run(*args):
            result=subprocess.run(base+list(args),env=env,text=True,capture_output=True)
            assert result.returncode==0,result.stderr
            return json.loads(result.stdout)
        before=run();assert before['state']=='legacy'
        denied=subprocess.run(base+['--apply'],env=env,capture_output=True)
        assert denied.returncode!=0
        applied=run('--apply','--legacy-installers-retired','--legacy-writers-retired')
        assert applied['table_oid']==before['table_oid']
        assert run()['state']==('bridged' if layout.alias else 'current')
        assert run('--rollback')['state']=='legacy'


def test_portable_dump_excludes_execution_content_after_merge(installed_storage,tmp_path,monkeypatch):
    layout,store,old,new=installed_storage
    if not layout.alias:pytest.skip('Only content is execution-private')
    from management_portal.distribution import database as exporter
    from management_common.postgres import configuration as pgconfig
    monkeypatch.setattr(exporter,'_database_schema',lambda s:new if s=='resource_registry' else 'absent_'+s)
    monkeypatch.setattr(pgconfig,'postgres_settings',lambda:{'bin':str(_binary('pg_dump').parent),'lib':_postgres_environment()['LD_LIBRARY_PATH'].split(':')[0]})
    store.append('execution-a','alice',{'change_id':'secret','text':'never-portable-execution-body'})
    with psycopg.connect(portal_database_url()) as c:layout.move(c,retired=True)
    with exporter.read_snapshot() as snap:
        rows=snap.rows('resource_registry','content_changes')
        assert len(rows)==1
        default=snap.dump({})
        # Even a broad legacy selector/archive must not leak this runtime fact.
        broad=snap.dump({('resource_registry','content_changes'):rows},
                        frozen_history=[{'source_schema':'resource_registry','source_table':'content_changes','row':rows[0]}])
    for script in [default,broad]:
        assert 'never-portable-execution-body' not in script
        target='portable_'+uuid4().hex
        with psycopg.connect(portal_database_url(),autocommit=True) as admin:
            admin.execute(f'CREATE DATABASE {target}')
            try:
                with psycopg.connect(psycopg.conninfo.make_conninfo(portal_database_url(),dbname=target)) as c:
                    c.execute(script)
                    assert c.execute('SELECT count(*) FROM resource_registry.content_changes').fetchone()[0]==0
            finally:admin.execute(f'DROP DATABASE {target}')
    assert len(store.for_execution('execution-a','alice'))==1


def test_original_backups_preserve_acl_and_sequence_permissions(installed_storage,tmp_path):
    """Persist synthetic source/merged archives; restore proves ACL, not only rows."""
    from pathlib import Path
    from shutil import copyfile
    layout,store,old,new=installed_storage
    role='acl_'+uuid4().hex[:12]
    with psycopg.connect(portal_database_url()) as c:
        c.execute(f'CREATE ROLE {role}')
        c.execute(f'GRANT USAGE ON SCHEMA {old},{new} TO {role}')
        c.execute(f'GRANT SELECT,INSERT ON {old}.{layout.source} TO {role}')
        if layout.alias:c.execute(f'GRANT USAGE ON SEQUENCE {old}.content_changes_ordinal_seq TO {role}')
    fill(layout,store)
    out=Path(os.environ.get('TFI_RELOCATION_EVIDENCE_DIR',str(tmp_path)))
    out.mkdir(parents=True,exist_ok=True)
    receipts=[]
    def acl(c,address):
        return c.execute('SELECT relacl::text FROM pg_class WHERE oid=%s::regclass',(address,)).fetchone()[0]
    try:
        with psycopg.connect(portal_database_url()) as c:
            original_acl=acl(c,layout.address(c))
        for phase in ('source','merged'):
            if phase=='merged':
                with psycopg.connect(portal_database_url()) as c:layout.move(c,retired=True)
            archive=out/(('content' if layout.alias else 'types')+'-'+phase+'.dump')
            subprocess.run([str(_binary('pg_dump')),'--dbname',portal_database_url(),'-Fc','-n',old,'-n',new,'-f',str(archive)],env=_postgres_environment(),check=True,capture_output=True)
            dbname='acl_restore_'+uuid4().hex
            with psycopg.connect(portal_database_url(),autocommit=True) as admin:
                admin.execute(f'CREATE DATABASE {dbname}')
                try:
                    dsn=psycopg.conninfo.make_conninfo(portal_database_url(),dbname=dbname)
                    subprocess.run([str(_binary('pg_restore')),'--dbname',dsn,str(archive)],env=_postgres_environment(),check=True,capture_output=True)
                    with psycopg.connect(dsn) as c:
                        assert acl(c,layout.address(c))==original_acl
                        pre=layout.inspect(c);post=layout.move(c,retired=True)
                        assert pre['table_oid']==post['table_oid']
                        c.commit()
                        c.execute(f'SET ROLE {role}')
                        assert c.execute(f'SELECT count(*) FROM {layout.address(c)}').fetchone()[0]==1
                        if layout.alias:
                            c.execute(f"INSERT INTO {old}.content_changes(change_id,execution_id,actor,payload) VALUES('role-write','e','a','{{}}')")
                        c.commit();c.execute('RESET ROLE')
                        restored=layout.move(c,rollback=True)
                        assert acl(c,layout.address(c))==original_acl
                        receipts.append({'phase':phase,'restored_before':pre,'merged':post,'rollback':restored,'acl_preserved':True})
                finally:admin.execute(f'DROP DATABASE {dbname}')
        (out/(('content' if layout.alias else 'types')+'-recovery.json')).write_text(json.dumps(receipts,indent=2))
    finally:
        with psycopg.connect(portal_database_url()) as c:c.execute(f'DROP OWNED BY {role}');c.execute(f'DROP ROLE {role}')


def test_content_two_connections_compete_for_same_change_id(installed_storage):
    layout,store,old,new=installed_storage
    if not layout.alias:pytest.skip('Content uniqueness competition')
    with psycopg.connect(portal_database_url()) as c:layout.move(c,retired=True)
    ready=Barrier(2)
    def old_writer():
        with psycopg.connect(portal_database_url()) as c:
            ready.wait()
            try:
                c.execute(f'INSERT INTO {old}.content_changes(change_id,execution_id,actor,payload) VALUES(%s,%s,%s,%s)',
                          ('same','execution-a','alice','{"change_id":"same","writer":"old"}'))
                c.commit();return 'written'
            except psycopg.errors.UniqueViolation:return 'duplicate'
    def new_writer():
        ready.wait()
        try:store.append('execution-a','alice',{'change_id':'same','writer':'new'});return 'written'
        except psycopg.errors.UniqueViolation:return 'duplicate'
    with ThreadPoolExecutor() as pool:
        a,b=pool.submit(old_writer),pool.submit(new_writer)
        assert sorted([a.result(timeout=5),b.result(timeout=5)])==['duplicate','written']
    assert len(store.for_execution('execution-a','alice'))==1
    store.append('execution-a','alice',{'change_id':'next'})
    assert [r['change_id'] for r in store.for_execution('execution-a','alice')]==['same','next']
