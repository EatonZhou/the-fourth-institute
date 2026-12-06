"""Preview facts read persisted owner snapshots without bootstrap or migration.

:module: resource.service
"""
import json
import secrets
from unittest.mock import Mock

import pytest
from psycopg import sql

from management_common.portal.database import portal_database
from management_portal.resources import project_registry; from management_portal.workbench.integration import resource_index_backend; from management_portal.society_service.shared import resource_index_store
from management_portal.resources import registry_store, collaboration_registry


@pytest.fixture
def database():
    # conftest selects a disposable PostgreSQL server; this schema belongs only
    # to the case and is deliberately absent until the case installs fixtures.
    db = portal_database(schema='rf_' + secrets.token_hex(4))
    yield db
    db.close()


def install_registry(db, documents=()):
    with db.install_schema() as conn:
        for statement in registry_store._DDL:
            conn.execute(statement)
        conn.execute('CREATE TABLE registry_meta (key TEXT PRIMARY KEY, value TEXT)')
        conn.execute('CREATE TABLE deleted_identities (kind TEXT NOT NULL, resource_id TEXT NOT NULL, PRIMARY KEY(kind, resource_id))')
        conn.execute('INSERT INTO registry_meta VALUES (%s,%s)', ('schema', registry_store.SCHEMA_VERSION))
        registry_store.initialize_current_owner_tables(conn, db.schema)
        for collection, identifier, document in documents:
            conn.execute('INSERT INTO registry_collections VALUES (%s,7) ON CONFLICT DO NOTHING', (collection,))
            table = sql.Identifier(registry_store.collection_table(collection))
            conn.execute(sql.SQL('INSERT INTO {} VALUES (%s,%s,7,%s)').format(table),
                         (collection, identifier, json.dumps(document)))


def install_index(db, records=()):
    with db.install_schema() as conn:
        conn.execute('CREATE TABLE resource_index_adapters (adapter TEXT PRIMARY KEY, content_changed_at TEXT)')
        conn.execute("INSERT INTO resource_index_adapters VALUES ('article', 'stable-revision')")
        conn.execute('CREATE TABLE resource_index_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        conn.execute('CREATE TABLE resource_index_records (resource_id TEXT PRIMARY KEY, adapter TEXT, record_json JSONB)')
        conn.execute('INSERT INTO resource_index_meta VALUES (%s,%s),(%s,%s)',
            ('schema', resource_index_store.RESOURCE_INDEX_STORE_SCHEMA, 'index_updated_at', 'stable-revision'))
        for record in records:
            conn.execute('INSERT INTO resource_index_records VALUES (%s,%s,%s)',
                (record['resource_id'], record['source']['adapter'], json.dumps(record)))


def test_readonly_fact_entrypoints_exist_without_service_construction():
    assert callable(getattr(registry_store.RegistryStore, 'readonly_snapshots', None))
    assert callable(getattr(collaboration_registry.CollaborationDescriptorStore, 'readonly_lists', None))
    assert callable(getattr(project_registry, 'projects_readonly', None))
    assert callable(getattr(resource_index_store.IndexStore, 'readonly_authorization_snapshot', None))
    assert callable(getattr(resource_index_backend, 'readonly_authorization_snapshot', None))


def test_registry_readonly_snapshot_never_initializes_and_detaches(database, monkeypatch):
    install_registry(database, [('resident', 'resident_0123456789ab', {'answer': [1]}),
                                ('family', 'family_0123456789ab', {'answer': [2]})])
    store = registry_store.RegistryStore()
    store.database = database
    monkeypatch.setattr(store, 'install', Mock(side_effect=AssertionError('must not initialize')))
    monkeypatch.setattr(database, 'install_schema', Mock(side_effect=AssertionError('must not bootstrap')))
    result = store.readonly_snapshots('resident', 'family', 'lineage')
    assert result == {'resident': (7, {'resident_0123456789ab': {'answer': [1]}}),
                      'family': (7, {'family_0123456789ab': {'answer': [2]}}), 'lineage': (0, {})}
    result['resident'][1]['resident_0123456789ab']['answer'].append(99)
    assert store.readonly_snapshot('resident')[1]['resident_0123456789ab']['answer'] == [1]
    assert not store._ready


def test_collaboration_and_project_facts_do_not_migrate_or_cache(database, monkeypatch):
    rid = 'resident_0123456789ab'
    descriptor = {'schema': collaboration_registry.COLLABORATION_DESCRIPTOR_SCHEMA, 'resource_id': rid,
                  'title': 'Author', 'project_ids': ['Alpha'],
                  'attributes': {}, 'relations': [], 'updated_at': '2026-11-26T00:00:00Z'}
    project = {'id': 'Alpha', 'directory': {'owner_id': 'Alpha'}, 'status': 'active', 'created_by': {'user': 'alice'}}
    document = {'schema_version': 1, 'status_vocab': [], 'tag_vocab': [{'legacy': 'unchanged'}],
                'projects': [project]}
    with database.install_schema():
        pass
    install_registry(database, [('resident', rid, descriptor),
                                (project_registry.COLLECTION, project_registry.DOCUMENT_ID, document)])
    store = registry_store.RegistryStore()
    store.database = database
    monkeypatch.setattr(project_registry, 'get_registry_store', lambda: store)
    monkeypatch.setattr(store, 'install', Mock(side_effect=AssertionError('bootstrap')))
    monkeypatch.setattr(store, 'writer', Mock(side_effect=AssertionError('writer')))
    monkeypatch.setattr(project_registry, 'load', Mock(side_effect=AssertionError('load migration')))
    cache = project_registry._project_cache
    monkeypatch.setattr(cache, 'read', Mock(side_effect=AssertionError('cached project read')))
    descriptors = collaboration_registry.CollaborationDescriptorStore(registry=store)
    result = descriptors.readonly_lists('resident', 'lineage', 'family')
    assert result['resident'][0]['project_ids'] == ['Alpha']
    assert result['lineage'] == result['family'] == []
    assert descriptors._records == descriptors._revisions == {}
    assert project_registry.projects_readonly() == [project]
    assert project_registry._project_cache is cache
    assert store.readonly_snapshot(project_registry.COLLECTION)[1] == {project_registry.DOCUMENT_ID: document}
    with pytest.raises(ValueError, match='workspace'):
        descriptors.readonly_lists('workspace')


def test_index_readonly_facts_use_persisted_snapshot_without_workers(database, monkeypatch):
    record = {'resource_id': 'article_0123456789ab', 'resource_type': 'article', 'title': 'Paper',
              'source': {'adapter': 'article'},
              'attributes': {'project_ids': ['Alpha'], 'relations': [], 'created_by': 'alice'}}
    install_index(database, [record])
    monkeypatch.setattr(resource_index_store, 'portal_database', lambda **kw: database)
    monkeypatch.setattr(resource_index_store.IndexStore, '__init__', Mock(side_effect=AssertionError('store constructor')))
    monkeypatch.setattr(resource_index_backend.ResourceIndexService, '__init__', Mock(side_effect=AssertionError('index worker')))
    monkeypatch.setattr(resource_index_backend, 'get_service', Mock(side_effect=AssertionError('service singleton')))
    monkeypatch.setattr(database, 'install_schema', Mock(side_effect=AssertionError('schema bootstrap')))
    expected = {'revision': 'stable-revision', 'records': [
        {k: record[k] for k in ('resource_id', 'resource_type', 'title', 'attributes')}]}
    result = resource_index_backend.readonly_authorization_snapshot()
    assert result == expected
    result['records'][0]['attributes']['project_ids'].append('unpersisted')
    assert resource_index_store.IndexStore.readonly_authorization_snapshot() == expected
    # The existing in-memory projection has the same public contract.
    import threading
    warm = object.__new__(resource_index_store.IndexStore)
    warm._lock = threading.RLock()
    warm._index_updated_at = 'stable-revision'
    warm._records = {record['resource_id']: record}
    assert warm.authorization_snapshot() == expected


@pytest.mark.parametrize('target', ['registry', 'index'])
def test_cold_missing_schema_is_error_without_creation(database, monkeypatch, target):
    import psycopg
    store = registry_store.RegistryStore()
    store.database = database
    monkeypatch.setattr(resource_index_store, 'portal_database', lambda **kw: database)
    read = (lambda: store.readonly_snapshot('resident')) if target == 'registry' else resource_index_store.IndexStore.readonly_authorization_snapshot
    with pytest.raises(Exception, match='(?i)(schema|namespace|does not exist|不存在)'):
        read()
    with psycopg.connect(database.dsn) as conn:
        assert conn.execute('SELECT 1 FROM pg_namespace WHERE nspname=%s', (database.schema,)).fetchone() is None


@pytest.mark.parametrize('target', ['registry', 'index'])
def test_existing_schema_missing_tables_is_error_without_creation(database, monkeypatch, target):
    import psycopg
    with database.install_schema() as conn:
        conn.execute('CREATE TABLE sentinel (value TEXT)')
    store = registry_store.RegistryStore()
    store.database = database
    monkeypatch.setattr(resource_index_store, 'portal_database', lambda **kw: database)
    read = (lambda: store.readonly_snapshot('resident')) if target == 'registry' else resource_index_store.IndexStore.readonly_authorization_snapshot
    with pytest.raises(psycopg.errors.UndefinedTable):
        read()
    with database.readonly_snapshot() as conn:
        tables = conn.execute('SELECT tablename FROM pg_tables WHERE schemaname=current_schema()').fetchall()
    assert [row[0] for row in tables] == ['sentinel']


@pytest.mark.parametrize('target', ['registry', 'index'])
def test_old_incompatible_columns_fail_without_upgrade(database, monkeypatch, target):
    import psycopg
    store = registry_store.RegistryStore()
    store.database = database
    monkeypatch.setattr(resource_index_store, 'portal_database', lambda **kw: database)
    if target == 'registry':
        install_registry(database)
        table, column, relation = registry_store.collection_table('resident'), 'document_json', 'TABLE'
        read = lambda: store.readonly_snapshot('resident')
    else:
        install_index(database)
        table, column, relation = 'resource_index_records', 'record_json', 'TABLE'
        read = resource_index_store.IndexStore.readonly_authorization_snapshot
    with database.connect() as conn:
        conn.execute(f'ALTER {relation} {table} RENAME COLUMN {column} TO legacy_payload')
    with pytest.raises(psycopg.errors.UndefinedColumn):
        read()
    with database.readonly_snapshot() as conn:
        columns = [row[0] for row in conn.execute(
            'SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name=%s',
            (table,)).fetchall()]
    assert 'legacy_payload' in columns and column not in columns


@pytest.mark.parametrize('target', ['registry', 'index', 'project'])
@pytest.mark.parametrize('label', ['different-format', None])
def test_format_labels_do_not_gate_or_rewrite_persisted_facts(database, monkeypatch, target, label):
    store = registry_store.RegistryStore()
    store.database = database
    monkeypatch.setattr(project_registry, 'get_registry_store', lambda: store)
    monkeypatch.setattr(resource_index_store, 'portal_database', lambda **kw: database)
    if target == 'project':
        project = {'id': 'Alpha', 'directory': {'owner_id': 'Alpha'}}
        document = {'projects': [project]}
        if label is not None:
            document['schema_version'] = label
        install_registry(database, [(project_registry.COLLECTION, project_registry.DOCUMENT_ID, document)])
        read = project_registry.projects_readonly
        expected = [project]
        sql = 'SELECT document_json FROM ' + registry_store.collection_table(project_registry.COLLECTION)
    else:
        if target == 'registry':
            install_registry(database, [('resident', 'resident_0123456789ab', {'value': 'kept'})])
            table = 'registry_meta'
            read = lambda: store.readonly_snapshot('resident')
            expected = (7, {'resident_0123456789ab': {'value': 'kept'}})
        else:
            install_index(database)
            table = 'resource_index_meta'
            read = resource_index_store.IndexStore.readonly_authorization_snapshot
            expected = {'revision': 'stable-revision', 'records': []}
        with database.connect() as conn:
            if label is None:
                conn.execute(f"DELETE FROM {table} WHERE key='schema'")
            else:
                conn.execute(f"UPDATE {table} SET value=%s WHERE key='schema'", (label,))
        sql = f"SELECT value FROM {table} WHERE key='schema'"
    with database.readonly_snapshot() as conn:
        before = conn.execute(sql).fetchall()
    assert read() == expected
    with database.readonly_snapshot() as conn:
        assert conn.execute(sql).fetchall() == before


def test_registry_preview_ignores_ambient_uncommitted_writer(database):
    install_registry(database, [('resident', 'resident_0123456789ab', {'value': 'committed'})])
    store = registry_store.RegistryStore()
    store.database = database
    with database.transaction() as conn:
        conn.execute("UPDATE discovery_descriptors SET document_json=%s", (json.dumps({'value': 'pending'}),))
        conn.execute('UPDATE registry_collections SET revision=8')
        assert store.readonly_snapshot('resident') == (7, {'resident_0123456789ab': {'value': 'committed'}})
    assert store.readonly_snapshot('resident') == (8, {'resident_0123456789ab': {'value': 'pending'}})


@pytest.mark.parametrize('corruption', ['registry_object', 'index_identity', 'index_fields'])
def test_format_label_removal_keeps_content_validation(database, monkeypatch, corruption):
    store = registry_store.RegistryStore()
    store.database = database
    monkeypatch.setattr(resource_index_store, 'portal_database', lambda **kw: database)
    if corruption == 'registry_object':
        # Model a restored, incompatible owner table predating the JSON constraint.
        install_registry(database)
        with database.transaction() as conn:
            conn.execute('ALTER TABLE discovery_descriptors DROP CONSTRAINT discovery_descriptors_document_json_check')
            conn.execute("INSERT INTO discovery_descriptors VALUES ('resident', 'fixture', 7, '[]')")
        with pytest.raises(RuntimeError, match='must be an object'):
            store.readonly_snapshot('resident')
    else:
        record = {'resource_id': 'article_0123456789ab', 'resource_type': 'article', 'title': 'Paper',
                  'source': {'adapter': 'article'}, 'attributes': {'project_ids': [], 'relations': []}}
        install_index(database, [record])
        with database.connect() as conn:
            if corruption == 'index_identity':
                conn.execute("UPDATE resource_index_records SET resource_id='article_111111111111'")
            else:
                conn.execute("UPDATE resource_index_records SET record_json='[]'")
        with pytest.raises((ValueError, RuntimeError)):
            resource_index_store.IndexStore.readonly_authorization_snapshot()


@pytest.mark.parametrize('directory', [None, {'owner_id': 'other'}, {'owner_id': 'Alpha', 'origin': 'created'}])
def test_project_owner_rejection_preserves_catalog(database, monkeypatch, directory):
    record = {'id': 'Alpha'}
    if directory is not None:
        record['directory'] = directory
    doc = {'projects': [record]}
    store = registry_store.RegistryStore()
    store.database = database
    store.install()
    with store.writer(project_registry.COLLECTION) as writer:
        writer.put(project_registry.COLLECTION, project_registry.DOCUMENT_ID, doc)
    monkeypatch.setattr(project_registry, 'get_registry_store', lambda: store)
    project_registry.clear_cache()
    before = store.readonly_snapshot(project_registry.COLLECTION)
    for read in (project_registry.projects_readonly, project_registry.load):
        with pytest.raises(ValueError, match='Project owner ID'):
            read()
    with pytest.raises(ValueError, match='Project owner ID'), project_registry.mutate():
        pytest.fail('invalid catalog reached the editor')
    assert store.readonly_snapshot(project_registry.COLLECTION) == before


def test_project_edit_rolls_back_with_catalog_callback(database, monkeypatch):
    store = registry_store.RegistryStore()
    store.database = database
    store.install()
    monkeypatch.setattr(project_registry, 'get_registry_store', lambda: store)
    project_registry.clear_cache()
    record = {'id': 'Alpha', 'description': 'before', 'directory': {'owner_id': 'Alpha'}}
    with store.writer(project_registry.COLLECTION) as writer:
        writer.put(project_registry.COLLECTION, project_registry.DOCUMENT_ID, {'projects': [record]})
    before = store.readonly_snapshot(project_registry.COLLECTION)

    def abort(payload, connection):
        assert payload['projects'][0]['description'] == 'edited'
        assert connection.in_transaction
        raise RuntimeError('callback aborted')

    with pytest.raises(RuntimeError, match='callback aborted'), project_registry.mutate(before_commit=abort) as payload:
        payload['projects'][0]['description'] = 'edited'
    assert store.readonly_snapshot(project_registry.COLLECTION) == before


@pytest.mark.parametrize('method', ['snapshots', 'readonly_snapshots'])
def test_batched_snapshots_read_each_requested_owner_once(database, monkeypatch, method):
    from management_common.postgres.database import PostgresConnection

    extra = 'aibackend'
    documents = [('resident', 'one', {'role': 'resident'}), ('family', 'one', {'role': 'family'}),
                 (extra, 'one', {'extension': True})]
    install_registry(database, documents)
    store = registry_store.RegistryStore()
    store.database = database
    reads = []
    execute = PostgresConnection.execute

    def observe(connection, statement, *args, **kwargs):
        if isinstance(statement, str) and statement.startswith('SELECT collection, document_id, document_json'):
            reads.append(statement.split(' FROM ')[1].split()[0])
        return execute(connection, statement, *args, **kwargs)

    monkeypatch.setattr(PostgresConnection, 'execute', observe)
    result = getattr(store, method)('resident', 'family', extra, 'family', 'repo')
    assert result == {**{kind: (7, {key: doc}) for kind, key, doc in documents}, 'repo': (0, {})}
    assert reads == [registry_store.collection_table('resident'), registry_store.collection_table(extra),
                     registry_store.collection_table('repo')]
