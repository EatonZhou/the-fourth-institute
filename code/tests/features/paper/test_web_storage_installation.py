"""Explicit feature installation against a disposable PostgreSQL server.

:module: platform.data
"""
import importlib
import re
from unittest.mock import patch

import psycopg
import pytest
from psycopg.types.json import Jsonb

from management_common.domain_database import DomainDatabase
from tests.support.feature_storage_installation_support import configured, runtime  # noqa: F401 - fixtures

# Keep parameter IDs stable when owner modules move.
OWNERS = {
    'identity_store': 'permission_system.access.identity_store',
    'access_audit_store': 'permission_system.access.access_audit_store',
    'avatar_database': 'identity.avatar_database',
    'mailbox_todos': 'resources.mailbox_todos',
    'presentation_store': 'identity.presentation_store',
    'conversation_receipt_store': 'management_common.state.reads',
    'chatroom_store': 'features.chatroom.store',
    'wall_store': 'features.wall.store',
    'notice_store': 'features.notice_board.store',
    'model_api_store': 'execution.providers.model_api_store',
    'article_build_store': 'features.article.build_store',
    'article_comments': 'features.article.comments',
    'paper_state_store': 'features.paper.state_store',
    'pulse_publication_store': 'features.pulse.publication_store',
    'research_map_store': 'features.projects.map_store',
    'semantic_search_store': 'resources.semantic_search_store',
    'distribution.store': 'distribution.store',
    'telepus.contacts_store': 'features.telepus.contacts_store',
    'paper_reader_annotations': 'features.paper.reader_annotations',
    'paper_reader_service': 'features.paper.reader_documents',
    'paper_translation_cache': 'features.paper.translation_cache',
}
PAPER_OWNERS = {
    'paper_reader_annotations': 'reader_annotations',
    'paper_reader_service': 'reader_service', 'paper_translation_cache': 'reader_translation',
}

def domain(name, module):
    if name in PAPER_OWNERS:
        return DomainDatabase('paper', PAPER_OWNERS[name], module.DDL)
    return module.database()


def schemas(config):
    with psycopg.connect(config.database_url) as conn:
        return {r[0] for r in conn.execute('SELECT nspname FROM pg_namespace')}


@pytest.mark.parametrize('name', OWNERS)
def test_owner_cold_install_reads_and_reinstall(configured, name):
    module = importlib.import_module(OWNERS[name] if name == 'conversation_receipt_store' else 'management_portal.' + OWNERS[name])
    db = domain(name, module)
    assert db.database.schema not in schemas(configured)
    first_table = re.search(r'CREATE TABLE IF NOT EXISTS\s+(\w+)', module.DDL).group(1)
    with pytest.raises(psycopg.errors.UndefinedTable):
        with db.read() as conn:
            conn.execute('SELECT * FROM ' + first_table)
    assert db.database.schema not in schemas(configured)
    module.install()
    with db.database.transaction() as conn:
        # Native JSON and nullable facts survive another explicit owner install.
        conn.execute('CREATE TABLE b7_preservation_probe (value JSONB, optional TEXT)')
        conn.execute('INSERT INTO b7_preservation_probe VALUES (%s,NULL)', (Jsonb({'nested': [None, True, 3]}),))
    module.install()
    execute = psycopg.Connection.execute
    statements = []
    def observed(connection, query, *args, **kwargs):
        statements.append(str(query))
        return execute(connection, query, *args, **kwargs)
    with patch.object(psycopg.Connection, 'execute', observed):
        with db.read() as conn:
            conn.execute('SELECT * FROM ' + first_table).fetchall()
            row = conn.execute('SELECT value,optional FROM b7_preservation_probe').fetchone()
        with db.transaction('business') as conn:
            conn.execute('UPDATE b7_preservation_probe SET optional=%s', ('normal-write',))
    assert row[0] == {'nested': [None, True, 3]} and row[1] is None
    assert not any(re.search(r'\b(CREATE|ALTER|DROP)\b', q, re.I) for q in statements)


@pytest.mark.parametrize('name', OWNERS)
def test_owner_failed_install_rolls_back_new_schema(configured, name, monkeypatch):
    module = importlib.import_module(OWNERS[name] if name == 'conversation_receipt_store' else 'management_portal.' + OWNERS[name])
    db = domain(name, module)
    if name in PAPER_OWNERS or name in {'chatroom_store', 'paper_state_store'}:
        monkeypatch.setattr(module, 'DDL', module.DDL + '\nSELECT 1/0;')
    else:
        monkeypatch.setattr(db, 'ddl', db.ddl + '\nSELECT 1/0;')
    with pytest.raises(psycopg.errors.DivisionByZero):
        module.install()
    assert db.database.schema not in schemas(configured)


@pytest.mark.usefixtures('configured')
def test_paper_storage_and_status_reads_do_not_start_workers():
    from management_common.tasks import runtime as task_runtime, store
    from management_portal.features.paper import asset_status, state_store, storage_installation
    from management_portal.features.paper.translation_cache import TranslationCache

    store.install()
    with patch.object(task_runtime, 'register') as register, patch.object(store, 'enqueue') as enqueue:
        storage_installation.install()
        assert state_store.get('notes', 'missing') is None
        assert asset_status.assets_job_status('paper_0123456789ab') == {}
        cache = TranslationCache(authenticate=lambda actor: actor, prepare=None, authorize_access=None)
        with pytest.raises(KeyError, match='translation task missing'):
            cache.get('reader', 'missing')
        register.assert_not_called()
        enqueue.assert_not_called()


def test_web_install_owner_coverage_and_idempotent_existing_data(configured):
    from management_portal.feature_storage import install_feature_storage
    install_feature_storage()
    for name in OWNERS:
        module = importlib.import_module(OWNERS[name] if name == 'conversation_receipt_store' else 'management_portal.' + OWNERS[name])
        db = domain(name, module)
        with db.read() as conn:
            for table in re.findall(r'CREATE TABLE IF NOT EXISTS\s+(\w+)', module.DDL):
                conn.execute('SELECT * FROM ' + table + ' LIMIT 0')
    from management_portal.resources import mailbox_todos; from management_portal.execution.providers import model_api_store
    with mailbox_todos.database().transaction() as conn:
        conn.execute("INSERT INTO mailbox_todos(todo_id,user_id,text,date,position,created_by,created_at,updated_at) VALUES ('todo_a','alice','keep','2026-11-30',1,'alice',now(),now())")
    with model_api_store.database().transaction() as conn:
        conn.execute("INSERT INTO apis(api_id,position,models,version,updated_at,updated_by) VALUES ('api_a',1,%s,1,now(),'alice')", (Jsonb([{'x': None}]),))
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            with conn.raw.transaction():
                conn.execute("INSERT INTO routes VALUES ('backend','route','missing')")
    install_feature_storage()
    with mailbox_todos.database().read() as conn:
        assert conn.execute('SELECT text,version,indent,completed FROM mailbox_todos').fetchone()[0] == 'keep'
    with model_api_store.database().read() as conn:
        assert conn.execute('SELECT models FROM apis').fetchone()[0] == [{'x': None}]


def test_identity_issuer_lock_no_install_and_rolls_back(configured):
    from management_portal.permission_system.access import identity_store
    identity_store.install()
    db = identity_store.database()
    with db.transaction() as conn:
        conn.execute("INSERT INTO user_accounts(username,display_name,email,status,session_version,created_at,updated_at,updated_by) VALUES ('alice','Alice','','active',1,now(),now(),'alice')")
    with patch.object(DomainDatabase, 'install', side_effect=AssertionError('business called installer')):
        with pytest.raises(RuntimeError, match='rollback'):
            with db.transaction() as conn:
                identity_store.lock_active_user(conn, 'alice')
                conn.execute("UPDATE user_accounts SET status='disabled' WHERE username='alice'")
                raise RuntimeError('rollback')
        assert identity_store.user_status('alice') == 'active'
        with db.transaction() as conn:
            with pytest.raises(PermissionError): identity_store.lock_active_user(conn, 'missing')
        with db.transaction() as conn:
            conn.execute("UPDATE user_accounts SET status='disabled' WHERE username='alice'")
        with db.transaction() as conn:
            with pytest.raises(PermissionError): identity_store.lock_active_user(conn, 'alice')


def test_reader_delete_uses_installed_tables_atomically(configured, monkeypatch):
    from management_portal.features.paper import reader_service as service, reader_documents as documents, reader_annotations as annotations
    for owner in (service, annotations): owner.install()
    reader = service.ReaderService(locate=lambda p: None, authorize=lambda a,p: None, deleted=lambda p: True)
    from management_common.portal.database import portal_database
    from management_common.state import deletions

    with portal_database(schema='resource_registry').install_schema() as conn:
        deletions.initialize(conn)
        deletions.record(conn, 'paper', 'paper_a', cause='cleanup', deleted_by='fixture')
    objects = [{'kind': 'paper', 'resource_id': 'paper_a'}]
    with reader.database.transaction() as conn:
        conn.execute("INSERT INTO reader_attachment_heads(paper_id,attachment_id) VALUES ('paper_a','attachment_a')")
    original = documents.purge_paper_records
    def fail_after_purge(conn, paper):
        original(conn, paper)
        raise RuntimeError('failure during purge')
    with patch.object(DomainDatabase, 'install', side_effect=AssertionError('delete called installer')):
        with monkeypatch.context() as m:
            m.setattr(documents, 'purge_paper_records', fail_after_purge)
            with pytest.raises(RuntimeError, match='during purge'): documents.cleanup_reader(objects, 'cleanup')
        with reader.database.read() as conn:
            assert conn.execute('SELECT count(*) FROM reader_attachment_heads').fetchone()[0] == 1
        documents.cleanup_reader(objects, 'cleanup')
        with reader.database.read() as conn:
            assert conn.execute('SELECT count(*) FROM reader_attachment_heads').fetchone()[0] == 0
