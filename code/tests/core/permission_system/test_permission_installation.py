"""Explicit permission owner installation and preservation on real PostgreSQL.

:module: platform.core
"""
import copy
import os
import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest

from management_common.postgres.database import PostgresDatabase
from management_portal.permission_system.engine import Engine
from management_portal.permission_system.engine.model import Entry
from management_portal.permission_system.engine.store import Store, ReadOnlyStore, EntryConflict, _table_ddl, _DDL
from management_portal.permission_system.par import PARPermissions
from management_portal.permission_system.scheme.repository import Schemes, SchemeConflict, builtin_documents, install_published_builtins


@pytest.fixture
def database():
    # The runner or standard Portal conftest supplies an isolated cluster.
    from tests.core.management_common.postgres_test_database import refuse_production, production_addresses
    dsn = os.environ['PORTAL_POSTGRES_TEST_DSN']
    refuse_production(dsn, production_addresses(dict(os.environ)))
    db = PostgresDatabase(dsn, schema='permission_install_' + uuid.uuid4().hex[:12])
    yield db
    db.close()
    with psycopg.connect(dsn, autocommit=True) as con:
        con.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(db.schema)))


def exists(database):
    with psycopg.connect(database.dsn) as con:
        return con.execute('SELECT 1 FROM pg_namespace WHERE nspname=%s', (database.schema,)).fetchone() is not None


def snapshot(store):
    with store.read() as con:
        return {t: sorted((dict(r) for r in store.execute(con, f'SELECT * FROM {{s}}.{t}').fetchall()), key=repr)
                for t in _table_ddl(_DDL)}


def test_cold_constructors_and_ordinary_reads_never_install(database):
    store = Store(database)
    Schemes(store)
    PARPermissions(store)
    PARPermissions(store, read_only=True)
    assert not exists(database)
    with store.transaction() as con:
        assert con.execute('SELECT 1').fetchone()[0] == 1
    with pytest.raises(psycopg.errors.UndefinedTable):
        Schemes(store).active()
    assert not exists(database)
    store.install()
    assert Schemes(store).active() == 'default'
    assert snapshot(store)['scheme_migrations'] == []


def seed(store):
    store.install()
    install_published_builtins(builtin_documents(), store=store)
    schemes = Schemes(store)
    rules = copy.deepcopy(schemes.get('default')['rules'])
    rules.update(scheme_id='custom', title='user edit')
    schemes.create(rules, actor='author')
    schemes.record_source('custom', 'default')
    with store.transaction() as con:
        store.execute(con, "INSERT INTO {s}.scheme_migrations VALUES ('retired', now())")
        store.execute(con, "INSERT INTO {s}.scheme_migration_history VALUES ('retired', '[{\"a\":\"RelayFamilyMessage\",\"original\":true}]')")
        store.record_user_authorization(con, resident_id='resident_111111111111', message_id='input',
            a='UpdateUser', resource_id='profile', authorization_id='receipt', credential_id='entry_receipt',
            issuer='author', source_digest='unchanged', evidence='original source', source_resident_id='resident_222222222222',
            bound_input_message_id='task', execution_id='execution', lifetime_seconds=None)
        store.add(con, [Entry('permit', 'permit', 'reader', 'UpdateUser', 'profile', version=7),
                        Entry('deny', 'deny', 'blocked', '@actions', '@resources', disabled=True, version=9)])
    return schemes


def test_installation_and_cold_reads_preserve_existing_rows(database):
    store = Store(database)
    schemes = seed(store)
    before = snapshot(store)
    store.install()
    Store(database).install()
    assert Schemes(store).get('custom')['rules']['title'] == 'user edit'
    assert schemes.source('custom')['scheme_id'] == 'default'
    PARPermissions(store).current()
    assert snapshot(store) == before
    # Server-enforced read-only connections reject DDL even for existing tables.
    reader_db = PostgresDatabase(make_conninfo(database.dsn, options='-c default_transaction_read_only=on'), schema=database.schema)
    try:
        reader = Store(reader_db)
        assert Schemes(reader).list()
        PARPermissions(reader).current()
        assert snapshot(reader) == before
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            reader.install()
    finally:
        reader_db.close()
    with pytest.raises(RuntimeError, match='read-only'):
        ReadOnlyStore(database).install()


def test_failed_install_rolls_back_schema_and_all_tables(database):
    store = Store(database, extra_ddl=(('bad', 'CREATE TABLE {s}.bad (id no_such_data_type);'),))
    with pytest.raises(psycopg.errors.UndefinedObject):
        store.install()
    assert not exists(database)
    Store(database).install()
    assert exists(database)


def test_concurrent_explicit_install_is_idempotent(database):
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: Store(database).install(), range(2)))
    assert set(snapshot(Store(database))) == set(_table_ddl(_DDL))


def test_scheme_and_entry_cas_rollback_and_revocation(database):
    store = Store(database)
    schemes = seed(store)
    rules = schemes.get('custom')['rules']
    rules['title'] = 'edited'
    assert schemes.update('custom', rules, expected_version=1, actor='editor') == 2
    before = snapshot(store)
    with pytest.raises(SchemeConflict):
        schemes.update('custom', rules, expected_version=1, actor='stale')
    assert snapshot(store) == before
    with pytest.raises(RuntimeError, match='rollback'):
        with store.transaction() as con:
            schemes.update('custom', rules, expected_version=2, actor='rollback', connection=con)
            store.delete(con, where='entry_id=%s', parameters=('permit',))
            raise RuntimeError('rollback')
    assert snapshot(store) == before
    engine = Engine(schemes.compiled('default').trees, store)
    assert engine.decide('reader', [('UpdateUser', 'profile')])[0].allowed
    assert not engine.decide('reader', [('UpdateUserStatus', '@shared')])[0].allowed
    with pytest.raises(EntryConflict):
        with store.transaction() as con:
            store.update(con, 'permit', expected_version=6, effect='permit', p='reader', a='UpdateUser', r='profile', disabled=True)
    assert snapshot(store) == before
    with store.transaction() as con:
        store.add(con, [Entry('deny_reader', 'deny', 'reader', 'UpdateUser', 'profile')])
    assert not engine.decide('reader', [('UpdateUser', 'profile')])[0].allowed
    with store.transaction() as con:
        store.delete(con, where='entry_id IN (%s,%s)', parameters=('permit','deny_reader'))
    assert not engine.decide('reader', [('UpdateUser', 'profile')])[0].allowed
    assert snapshot(store)['user_authorizations'] == before['user_authorizations']
    assert snapshot(store)['scheme_migration_history'] == before['scheme_migration_history']


def test_install_relaxes_user_authorizations_evidence_to_nullable_and_keeps_existing_rows(database):
    store = Store(database)
    store.install()
    with store.transaction() as con:
        store.record_user_authorization(
            con, resident_id='resident_111111111111', message_id='legacy_msg',
            a='UpdateUser', resource_id='profile', authorization_id='legacy_auth', credential_id='entry_legacy',
            issuer='author', source_digest='legacy_digest', evidence='legacy evidence',
            source_resident_id='resident_111111111111', bound_input_message_id='legacy_msg',
            execution_id='exec_legacy', lifetime_seconds=None,
        )
        store.execute(con, "ALTER TABLE {s}.user_authorizations ALTER COLUMN evidence SET NOT NULL")
    store.install()
    with store.transaction() as con:
        store.record_user_authorization(
            con, resident_id='resident_111111111111', message_id='new_msg',
            a='UpdateUser', resource_id='profile', authorization_id='new_auth', credential_id='entry_new',
            issuer='resident_222222222222', source_digest='new_digest', evidence=None,
            source_resident_id='resident_111111111111', bound_input_message_id='new_msg',
            execution_id='exec_new', lifetime_seconds=None,
        )
        legacy = store.user_authorizations(con, 'resident_111111111111', 'legacy_msg')
        created = store.user_authorizations(con, 'resident_111111111111', 'new_msg')
    assert legacy[0]['evidence'] == 'legacy evidence'
    assert created[0]['evidence'] is None
    assert created[0]['issuer'] == 'resident_222222222222'


@pytest.mark.parametrize('mode', ['permit', 'deny', 'disabled', 'task', 'duration', 'expired'])
def test_existing_profile_grants_are_never_expanded_or_resurrected(database, mode):
    import time
    store = Store(database)
    store.install()
    install_published_builtins(builtin_documents(), store=store)
    now = time.time()
    temporary = mode in {'task', 'duration', 'expired'}
    entry = Entry('profile_grant', 'deny' if mode == 'deny' else 'permit', 'resident', 'UpdateUser', 'profile',
                  version=7, disabled=mode == 'disabled', issued_by='issuer' if temporary else '',
                  issued_at=now - 60 if temporary else None,
                  expires_at=(now - 1 if mode == 'expired' else now + 3600) if temporary else None,
                  message_id='task_input' if mode == 'task' else '')
    with store.transaction() as con:
        store.add(con, [entry])
    before = snapshot(store)
    store.install()
    owner = PARPermissions(store)
    engine = Engine(owner.schemes.compiled('default').trees, store)
    assert [x.allowed for x in engine.decide('resident', [
        ('UpdateUser', 'profile'), ('UpdateUser', 'someone_else'),
        ('UpdateUserStatus', '@shared'), ('UpdateUserCategory', '@shared')])] == [
            mode in {'permit', 'task', 'duration'}, False, False, False]
    assert snapshot(store) == before
    with store.transaction() as con:
        store.delete(con, where='entry_id=%s', parameters=('profile_grant',))
    Store(database).install()
    PARPermissions(store).current()
    assert not engine.decide('resident', [('UpdateUser', 'profile')])[0].allowed
    assert not snapshot(store)['scheme_entries']
