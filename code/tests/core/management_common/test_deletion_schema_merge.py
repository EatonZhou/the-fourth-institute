"""Real PostgreSQL evidence for the deletion owner's rolling schema cutover.

:design: decision_4aa13bc21e8e
:module: platform.core
"""
import json
import subprocess
from uuid import uuid4

import psycopg
from psycopg import sql
import pytest

from management_common.directory.deletion_schema import inspect_claims, merge_claims
from management_common.portal.database import portal_database_url
from tests.core.management_common.postgres_test_database import _binary, _postgres_environment


@pytest.fixture
def pair():
    old, new = ('f5_' + uuid4().hex + suffix for suffix in ('_old', '_new'))
    with psycopg.connect(portal_database_url()) as c:
        c.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(old)))
        c.execute(sql.SQL('CREATE TABLE {}.claims (claim_id TEXT PRIMARY KEY, location TEXT NOT NULL, identity JSONB NOT NULL, '
                         'parent_identity JSONB NOT NULL, private_name TEXT NOT NULL, private_identity JSONB, '
                         'finished BOOLEAN NOT NULL DEFAULT FALSE)').format(sql.Identifier(old)))
    try:
        yield old, new
    finally:
        with psycopg.connect(portal_database_url()) as c:
            for name in (old, new):
                c.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(name)))


def insert(c, schema, key='pending', private=None, finished=False):
    c.execute(sql.SQL('INSERT INTO {}.claims VALUES (%s,%s,%s::jsonb,%s::jsonb,%s,%s::jsonb,%s)').format(sql.Identifier(schema)),
              (key, '/proof/' + key, '[1,2]', '[3,4]', '.tfi-delete-' + key, json.dumps(private), finished))


def rows(c, schema):
    return c.execute(sql.SQL('SELECT * FROM {}.claims ORDER BY claim_id').format(sql.Identifier(schema))).fetchall()


def test_move_preserves_oid_rows_all_inflight_shapes_and_old_sql(pair):
    old, new = pair
    with psycopg.connect(portal_database_url()) as c:
        for key, private, finished in [('claimed', None, False), ('renamed', [5,6], False), ('finished', [7,8], True)]:
            insert(c, old, key, private, finished)
        before = rows(c, old)
        oid = inspect_claims(c, old, new)['table_oid']
    with psycopg.connect(portal_database_url()) as c:
        assert merge_claims(c, old, new)['table_oid'] == oid
    with psycopg.connect(portal_database_url()) as c:
        assert rows(c, old) == rows(c, new) == before
        # Exact old initializer remains safe after the table becomes a view.
        c.execute(sql.SQL('CREATE TABLE IF NOT EXISTS {}.claims (claim_id TEXT PRIMARY KEY)').format(sql.Identifier(old)))
        c.execute(sql.SQL('INSERT INTO {}.claims (claim_id,location,identity,parent_identity,private_name) '
                         "VALUES ('defaults','/proof','[1,2]','[3,4]','.tfi-delete-defaults')").format(sql.Identifier(old)))
        assert next(x for x in rows(c,new) if x[0]=='defaults')[-1] is False
        c.execute(sql.SQL("DELETE FROM {}.claims WHERE claim_id='defaults'").format(sql.Identifier(new)))
        insert(c, old, 'old-writer')
        c.execute(sql.SQL('UPDATE {}.claims SET finished=TRUE WHERE claim_id=%s').format(sql.Identifier(old)), ('old-writer',))
        assert next(x for x in rows(c,new) if x[0]=='old-writer')[-1] is True
        c.execute(sql.SQL('DELETE FROM {}.claims WHERE claim_id=%s').format(sql.Identifier(new)), ('old-writer',))
        assert rows(c,old) == before
        assert merge_claims(c,old,new)['state'] == 'bridged'


def test_cutover_rolls_back_on_long_transaction_without_stopping_owner(pair):
    old, new = pair
    with psycopg.connect(portal_database_url()) as blocker:
        insert(blocker,old)
        blocker.commit()
        rows(blocker,old)  # retained ACCESS SHARE lock in an open transaction
        with pytest.raises(psycopg.errors.LockNotAvailable):
            with psycopg.connect(portal_database_url()) as c:
                merge_claims(c,old,new)
        assert inspect_claims(blocker,old,new)['state']=='legacy'
        insert(blocker,old,'still-live')
    with psycopg.connect(portal_database_url()) as c:
        merge_claims(c,old,new)
        assert len(rows(c,new))==2


def test_already_open_prepared_legacy_connection_continues(pair):
    old,new=pair
    with psycopg.connect(portal_database_url(),autocommit=True,prepare_threshold=0) as legacy:
        insert(legacy,old)
        before=rows(legacy,old)
        with psycopg.connect(portal_database_url()) as c:merge_claims(c,old,new)
        assert rows(legacy,old)==before
        insert(legacy,old,'after')
        assert len(rows(legacy,new))==2


def test_conflicting_target_never_merges_even_when_empty(pair):
    old,new=pair
    with psycopg.connect(portal_database_url()) as c:
        c.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(new)))
        c.execute(sql.SQL('CREATE TABLE {}.claims (other TEXT)').format(sql.Identifier(new)))
    with pytest.raises(RuntimeError,match='Conflicting'):
        with psycopg.connect(portal_database_url()) as c:merge_claims(c,old,new)


def test_old_filesystem_claim_recovers_with_new_owner_and_same_lock(pair,tmp_path,monkeypatch):
    from management_common.owned_path_deletion import OwnedPathDeletionStore
    from management_common.postgres.database import PostgresDatabase
    from management_common import secure_paths as fs
    old,new=pair
    legacy=OwnedPathDeletionStore()
    legacy.db=PostgresDatabase(portal_database_url(),schema=old)
    legacy.table=f'"{old}".claims'
    target=tmp_path/'owned'
    target.write_text('original')
    inode=target.stat(); identity=[inode.st_dev,inode.st_ino]
    rename=fs.rename_child_no_replace
    def interrupted(*args):
        rename(*args)
        raise SystemExit('old owner interrupted after rename')
    with monkeypatch.context() as patch:
        patch.setattr(fs,'rename_child_no_replace',interrupted)
        with pytest.raises(SystemExit):legacy.remove(target,identity)
    with psycopg.connect(portal_database_url()) as c:
        assert rows(c,old)[0][5] is not None
        merge_claims(c,old,new)
    current=OwnedPathDeletionStore()
    current.db=PostgresDatabase(portal_database_url(),schema=new,transaction_owner='owned_deletion')
    current.table=f'"{new}".claims'
    with legacy.db.advisory_lock(32101):
        with current.db.advisory_lock(32101,blocking=False) as held:assert held is False
    current.resume(target,identity)
    assert not target.exists() and not list(tmp_path.glob('.tfi-delete-*'))
    with psycopg.connect(portal_database_url()) as c:assert rows(c,old)==rows(c,new)==[]


def test_independent_owner_commits_even_when_same_schema_caller_rolls_back(pair):
    from management_common.postgres.database import PostgresDatabase
    old,_=pair
    caller=PostgresDatabase(portal_database_url(),schema=old)
    journal=PostgresDatabase(portal_database_url(),schema=old,transaction_owner='owned_deletion')
    callbacks=[]
    with pytest.raises(ValueError):
        with caller.transaction() as outer:
            insert(outer,old,'outer')
            caller.after_commit(lambda:callbacks.append('outer'))
            with journal.transaction() as inner:
                insert(inner,old,'durable')
                journal.after_commit(lambda:callbacks.append('journal'))
            raise ValueError('caller rollback')
    assert callbacks==['journal']
    with psycopg.connect(portal_database_url()) as c:assert [r[0] for r in rows(c,old)]==['durable']


def test_startup_refuses_unmigrated_raw_restore_without_creating_second_truth(pair,monkeypatch):
    from management_common.directory import deletion_schema
    old,new=pair
    monkeypatch.setattr(deletion_schema,'_database_schema',lambda name:old)
    with psycopg.connect(portal_database_url()) as c:
        insert(c,old)
    with pytest.raises(RuntimeError,match='Migrate'):
        with psycopg.connect(portal_database_url()) as c:
            c.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(new)))
            deletion_schema.initialize_owned_deletion_schema(c,new)
    with psycopg.connect(portal_database_url()) as c:
        assert inspect_claims(c,old,new)['state']=='legacy'
        assert len(rows(c,old))==1


@pytest.mark.parametrize('phase',['legacy','bridged'])
def test_original_pg_dump_restore_then_explicit_cutover(pair,tmp_path,phase):
    old,new=pair
    with psycopg.connect(portal_database_url()) as c:
        insert(c,old,'renamed',[5,6]);before=rows(c,old)
        if phase=='bridged':merge_claims(c,old,new)
    archive=tmp_path/'raw.dump'
    command=[str(_binary('pg_dump')),'--dbname',portal_database_url(),'-Fc','--schema',old,'--file',str(archive)]
    if phase=='bridged':command+=['--schema',new]
    subprocess.run(command,env=_postgres_environment(),check=True,capture_output=True)
    dbname='restore_'+uuid4().hex
    with psycopg.connect(portal_database_url(),autocommit=True) as admin:
        admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(dbname)))
        try:
            dsn=psycopg.conninfo.make_conninfo(portal_database_url(),dbname=dbname)
            subprocess.run([str(_binary('pg_restore')),'--dbname',dsn,'--no-owner',str(archive)],env=_postgres_environment(),check=True,capture_output=True)
            with psycopg.connect(dsn) as restored:
                assert rows(restored,old)==before
                assert inspect_claims(restored,old,new)['state']==phase
                merge_claims(restored,old,new)
                assert rows(restored,new)==before
        finally:
            admin.execute(sql.SQL('DROP DATABASE {}').format(sql.Identifier(dbname)))
