"""Feature owner import conflicts and release privacy retain authoritative values."""
import json
import pytest
from management_portal.resources.registry_store import get_registry_store, feature_registry_owners
from management_portal.features.article import record_storage as article
from management_portal.features.home_report import record_storage as report
from tests.support.directory_fixture_support import directory_owners
pytestmark=pytest.mark.isolated_storage_shape


def test_frozen_private_values_excluded(directory_owners):
    from management_portal.distribution.database import _private_runtime_fact
    for owner in (article, report):
        for kind, table in owner.TABLES.items():
            assert _private_runtime_fact('resource_registry', table, {'collection': kind}) == (kind in owner.PRIVATE_KINDS)


def test_duplicate_owner_cannot_override_core_storage(monkeypatch):
    from management_common import feature_contributions
    monkeypatch.setattr(feature_contributions,'contributions',lambda hook:(('conflict',{'tables':{'repo':'other'}}),))
    with pytest.raises(ValueError,match='Conflicting'):
        feature_registry_owners()


def test_owner_tables_restore_current_rows_idempotently(directory_owners, record_property):
    """Fresh/installed layouts and repeated offline import keep the current owner records intact."""
    from hashlib import sha256
    from psycopg.types.json import Jsonb

    store = get_registry_store()
    schema = 'feature_records_fixture'
    owners = (article, report)
    tables = {kind: table for owner in owners for kind, table in owner.TABLES.items()}
    with store.database.transaction() as connection:
        connection.execute(f'CREATE SCHEMA {schema}')
        for owner in owners:
            owner.OWNER['initialize'](connection, schema)
        from management_common.directory.dependencies import prepare_write
        prepare_write(connection)
        expected = {}
        for revision, (kind, table) in enumerate(tables.items(), 7):
            identifier = f'{kind}-kept'
            doc = {'unknown': [0, False, None], 'source': identifier}
            connection.execute(f'INSERT INTO {schema}.{table} '
                               '(collection,document_id,revision,document_json) VALUES (%s,%s,%s,%s)',
                               (kind, identifier, revision, Jsonb(doc)))
            expected[kind] = (identifier, revision, doc)
        for owner in owners:
            assert owner.restore(connection, schema) == 0

        indexes = connection.execute('SELECT indexname,indexdef FROM pg_indexes '
                                     'WHERE schemaname=%s ORDER BY indexname', (schema,)).fetchall()
        definitions = {row['indexname']: row['indexdef'] for row in indexes}
        for kind, table in tables.items():
            row = connection.execute(f'SELECT document_id,revision,document_json FROM {schema}.{table}').fetchone()
            assert (row['document_id'], row['revision'], row['document_json']) == expected[kind]
            assert definitions[table + '_revision_idx'].endswith('(revision)')
        guarded = connection.execute(
            'SELECT DISTINCT r.relname FROM pg_trigger t JOIN pg_class r ON r.oid=t.tgrelid '
            'JOIN pg_namespace n ON n.oid=r.relnamespace WHERE n.nspname=%s AND NOT t.tgisinternal '
            'ORDER BY r.relname', (schema,)).fetchall()
        assert [row[0] for row in guarded] == ['article_registration_records', 'report_records']
        record_property('index_definitions_sha256', sha256(json.dumps(definitions, sort_keys=True).encode()).hexdigest())
        record_property('owner_rows_sha256', sha256(json.dumps(expected, sort_keys=True).encode()).hexdigest())
