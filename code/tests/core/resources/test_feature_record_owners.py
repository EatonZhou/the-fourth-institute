"""Feature owner import conflicts and release privacy retain authoritative values."""
import json
import pytest
from management_portal.resources.registry_store import get_registry_store,collection_table,feature_registry_owners
from management_portal.features.article import record_storage as article
from management_portal.features.home_report import record_storage as report
from management_portal.features.deliverable_archive import record_storage as deliverable
from tests.support.directory_fixture_support import directory_owners
pytestmark=pytest.mark.isolated_storage_shape


def test_offline_conflict_rolls_back_prior_owner_import(directory_owners):
    s=get_registry_store();schema=s.database.schema
    originals={'article_restorations':{'original':[None,False,0],'unknown':{'unchanged':'opaque'}},
               'report_origin':{'report_id':'report_aaaaaaaaaaaa','revision':3,'created_by':'original'}}
    with s.writer('report_origin') as w:w.put('report_origin','origin',{'different':True})
    with s.database.transaction() as c:
        for kind,doc in originals.items():
            c.execute(f'INSERT INTO "{schema}".registry_documents VALUES (%s,\'origin\',91,%s::jsonb)',(kind,json.dumps(doc)))
    with pytest.raises(ValueError,match='disagree'):
        with s.database.transaction() as c:
            assert article.restore(c,schema)==1
            report.restore(c,schema)
    assert s.get('article_restorations','origin') is None
    with s.database.readonly_snapshot() as c:
        rows=c.execute(f'SELECT collection,revision,document_json FROM "{schema}".registry_documents WHERE document_id=\'origin\'').fetchall()
        assert {row['collection']:row['document_json'] for row in rows}==originals
        assert all(row['revision']==91 for row in rows)
    with s.writer('report_origin') as w:w.delete('report_origin','origin')
    with s.database.transaction() as c:
        assert article.restore(c,schema)==1
        assert report.restore(c,schema)==1
    for kind,doc in originals.items():
        assert s.get(kind,'origin')==doc
        with s.database.readonly_snapshot() as c:
            assert c.execute(f'SELECT revision FROM "{schema}".{collection_table(kind)} WHERE document_id=\'origin\'').fetchone()[0]==91


def test_selected_draft_is_refused_and_frozen_private_values_excluded(directory_owners):
    from management_portal.distribution.database import read_snapshot,_private_runtime_fact
    s=get_registry_store();rid='deliverable_aaaaaaaaaaaa'
    with s.writer('deliverable') as w:w.put('deliverable',rid,{'status':'draft','revision':1})
    with read_snapshot() as source:
        with pytest.raises(ValueError,match='private'):
            deliverable.selected_rows(source,{rid})
    for kind,table in {**article.TABLES,**report.TABLES}.items():
        if kind in {'article','report'}:continue
        for relation in (table,'registry_documents'):
            assert _private_runtime_fact('resource_registry',relation,{'collection':kind,'document_json':{'unknown':'private'}})
    for relation in ('deliverable_revision_records','registry_documents'):
        assert _private_runtime_fact('resource_registry',relation,{'collection':'deliverable_revisions','document_json':{'status':'draft'}})
        assert not _private_runtime_fact('resource_registry',relation,{'collection':'deliverable_revisions','document_json':{'status':'published'}})


def test_duplicate_owner_cannot_override_core_storage(monkeypatch):
    from management_common import feature_contributions
    monkeypatch.setattr(feature_contributions,'contributions',lambda hook:(('conflict',{'tables':{'repo':'other'}}),))
    with pytest.raises(ValueError,match='Conflicting'):
        feature_registry_owners()


def test_owner_tables_install_and_restore_legacy_rows_idempotently(directory_owners, record_property):
    """Fresh/installed layouts and repeated offline import keep all seven owner records intact."""
    from hashlib import sha256
    from psycopg.types.json import Jsonb

    store = get_registry_store()
    schema = 'feature_records_fixture'
    owners = (article, report, deliverable)
    tables = {kind: table for owner in owners for kind, table in owner.TABLES.items()}
    with store.database.transaction() as connection:
        connection.execute(f'CREATE SCHEMA {schema}')
        connection.execute(f'CREATE TABLE {schema}.registry_documents '
                           f'(LIKE "{store.database.schema}".registry_documents INCLUDING ALL)')
        for owner in owners:
            owner.OWNER['initialize'](connection, schema)
        expected = {}
        for revision, (kind, table) in enumerate(tables.items(), 7):
            identifier = 'deliverable_aaaaaaaaaaaa/12' if kind == 'deliverable_revisions' else f'{kind}-kept'
            doc = {'unknown': [0, False, None], 'source': identifier}
            connection.execute(f'INSERT INTO {schema}.registry_documents '
                               '(collection,document_id,revision,document_json) VALUES (%s,%s,%s,%s)',
                               (kind, identifier, revision, Jsonb(doc)))
            expected[kind] = (identifier, revision, doc)
        for owner in owners:
            assert owner.restore(connection, schema) == len(owner.TABLES)
            assert owner.restore(connection, schema) == 0
        assert connection.execute(f'SELECT count(*) FROM {schema}.registry_documents').fetchone()[0] == 0

        indexes = connection.execute('SELECT indexname,indexdef FROM pg_indexes '
                                     'WHERE schemaname=%s ORDER BY indexname', (schema,)).fetchall()
        definitions = {row['indexname']: row['indexdef'] for row in indexes}
        for kind, table in tables.items():
            row = connection.execute(f'SELECT document_id,revision,document_json FROM {schema}.{table}').fetchone()
            assert (row['document_id'], row['revision'], row['document_json']) == expected[kind]
            assert definitions[table + '_revision_idx'].endswith('(revision)')
        assert definitions['deliverable_revision_records_resource_idx'].endswith('(resource_id)')
        assert connection.execute(f'SELECT resource_id FROM {schema}.deliverable_revision_records').fetchone()[0] == 'deliverable_aaaaaaaaaaaa'
        guarded = connection.execute(
            'SELECT DISTINCT r.relname FROM pg_trigger t JOIN pg_class r ON r.oid=t.tgrelid '
            'JOIN pg_namespace n ON n.oid=r.relnamespace WHERE n.nspname=%s AND NOT t.tgisinternal '
            'ORDER BY r.relname', (schema,)).fetchall()
        assert [row[0] for row in guarded] == ['article_registration_records', 'report_records']
        record_property('index_definitions_sha256', sha256(json.dumps(definitions, sort_keys=True).encode()).hexdigest())
        record_property('owner_rows_sha256', sha256(json.dumps(expected, sort_keys=True).encode()).hexdigest())
