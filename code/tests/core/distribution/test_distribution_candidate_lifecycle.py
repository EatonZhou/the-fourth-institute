"""
:module: platform.core
"""
from contextlib import nullcontext
from copy import deepcopy
import json

import pytest

from management_portal.distribution import candidates
from management_portal.distribution.candidate_records import current_records
from management_portal.distribution.resource_dependencies import resolve
from tests.support.distribution_resource_dependencies_test_support import Source as DependencySource, selected, KNOWLEDGE


class Source:
    def __init__(self, records, tables):
        self.records, self.tables, self.queries = records, tables, []

    def rows(self, schema, table, *, predicates):
        return [r for r in self.tables.get((schema, table), [])
                if any(r.get(k) in ids for k, ids in predicates.items())]

    def read_index(self, **filters):
        self.queries.append(filters)
        assert filters, 'Candidate reads must bound the index query'
        records = {k: v for k, v in self.records.items()
                   if k in filters.get('resource_ids', self.records)
                   and (not filters.get('resource_type') or v['resource_type'] == filters['resource_type'])
                   and (not filters.get('query') or filters['query'] in (k+' '+v['title']).lower())}
        return current_records(self, records)


@pytest.mark.parametrize('descriptor_table', ['registry_documents', 'discovery_descriptors'])
@pytest.mark.parametrize('json_text', [False, True])
def test_deleted_missing_and_deleted_are_consistent_before_pagination(monkeypatch, json_text, descriptor_table):
    ids = ['lineage_'+c*12 for c in 'abcdef']
    records = {rid: {'resource_id':rid, 'resource_type':'lineage', 'title':rid} for rid in ids}
    source = Source(records, {
        ('lineage','lineages'):[{'lineage_id':rid, 'deleted_at':'2026-01-01' if n==1 else None}
                              for n,rid in enumerate(ids) if n!=2],
        ('resource_registry','deleted_identities'):[{'resource_id':ids[3]}],
        ('resource_registry',descriptor_table):[{'collection':'lineage','document_id':ids[4],
                                                    'document_json':json.dumps({'status':'deleted'}) if json_text else {'status':'deleted'}}]})
    monkeypatch.setattr(candidates, 'read_snapshot', lambda: nullcontext(source))
    page = candidates.candidate('SearchResources', {'resource_type':'lineage','limit':1})
    assert page['total']==2 and page['items'][0]['resource_id']==ids[0] and page['next_cursor']=='1'
    last = candidates.candidate('SearchResources', {'resource_type':'lineage','limit':1,'cursor':'1'})
    assert last['total']==2 and last['items'][0]['resource_id']==ids[5] and last['next_cursor']==''
    results = candidates.candidate('resolve_many', {'addresses':ids})['results']
    assert [r['ok'] for r in results]==[True,False,False,False,False,True]
    for rid in ids[1:5]:
        for op,args in [('ResolveResource',{'address':rid}),('GetLineage',{'lineage_id':rid}),('read',{'address':rid})]:
            with pytest.raises(KeyError): candidates.candidate(op,args)
    assert candidates.candidate('resolve',{'address':ids[0]})['resource']['resource_id']==ids[0]
    assert source.queries[-1]=={'resource_ids':[ids[0]]}
    assert records[ids[1]].get('attributes') is None  # No source index repair.
    source.tables['lineage','lineages'][0]['deleted_at']='2026-02-01'
    with pytest.raises(KeyError): candidates.candidate('resolve',{'address':ids[0]})


def test_registered_file_disappearance_and_workspace_authority(tmp_path):
    path=tmp_path/'idea.md';path.write_text('idea')
    records={'idea_x':{'resource_type':'idea','source':{'path':str(path)}},
             'workspace_x':{'resource_type':'workspace','source':{'path':str(tmp_path)}}}
    source=Source(records,{})
    assert set(current_records(source,records))=={'idea_x'}
    path.unlink()
    assert current_records(source,records)=={}


def test_missing_required_lineage_is_a_gap_not_a_selectable_structure():
    source=DependencySource()
    source.data['lineage','lineages']=[{**r,'deleted_at':'2026-01-01'} if r['lineage_id']==KNOWLEDGE else r
                                     for r in source.data['lineage','lineages']]
    result=resolve(selected('decision'),source)
    assert not result['valid']
    assert any(g['id']==KNOWLEDGE and 'missing' in g['reason'] for g in result['gaps'])


def test_project_registry_and_repo_canonical_root_are_authoritative(tmp_path):
    records = {'live': {'resource_type':'project'}, 'removed': {'resource_type':'project'},
               'repo_x': {'resource_type':'repo', 'source':{'path':str(tmp_path/'old')},
                          'attributes':{'canonical_checkout':str(tmp_path)}}}
    source = Source(records, {('resource_registry','registry_documents'):[
        {'collection':'project_registry','document_id':'projects',
         'document_json':json.dumps({'projects':[{'id':'live'}]})}]})
    assert set(current_records(source,records)) == {'live','repo_x'}


@pytest.mark.isolated_storage_shape
def test_registered_release_candidates_from_postgres(isolate_portal_databases):
    from psycopg.types.json import Jsonb
    from management_common.directory import dependencies
    from management_common.portal.database import portal_database
    from management_portal.distribution.database import read_snapshot
    from management_portal.features.article.record_storage import selected_rows as select_articles
    from management_portal.features.home_report.record_storage import selected_rows as select_reports
    from management_portal.features.article.resource_index import REGISTRY_PROJECTION as article
    from management_portal.features.home_report.store import REGISTRY_PROJECTION as report
    from management_portal.features.deliverable_archive.deliverable_index import REGISTRY_PROJECTION as deliverable
    from management_portal.features.deliverable_archive.record_storage import selected_rows as select_archive
    from management_portal.resources.config import resource_database_schema
    from management_portal.resources.registry_store import get_registry_store
    from management_portal.society_service.shared.resource_index_store import install_index_schema
    from tests.support.directory_fixture_support import install_directory_owners

    install_directory_owners()
    install_index_schema()
    registry = get_registry_store()
    pid, aid, rid, did = 'CandidateProject', 'article_aaaaaaaaaaaa', 'report_bbbbbbbbbbbb', 'deliverable_cccccccccccc'
    docs = {'article': {'resource_id': aid, 'title': 'Paper', 'project_ids': [pid]},
            'report': {'resource_id': rid, 'title': 'source-only report title', 'updated_at': '2026-01-01',
                       'revisions': {'1': {'private': 'source-only'}}},
            'deliverable': {'resource_id': did, 'status': 'withdrawn', 'revision': 2, 'title': 'Preview',
                            'summary': 'Published metadata', 'author_id': 'alice', 'created_by': 'alice',
                            'created_for': 'alice', 'projects': [pid], 'updated_at': '2026-01-02'}}
    with registry.writer('project_registry', *docs, 'deliverable_revisions', 'article_restorations') as w:
        w.put('project_registry', 'projects', {'projects': [{'id': pid}]})
        for kind, doc in docs.items():
            w.put(kind, doc['resource_id'], doc)
        for revision, status in [(1, 'draft'), (2, 'withdrawn')]:
            w.put('deliverable_revisions', f'{did}/{revision}', {'status': status})
        w.put('article_restorations', aid, {'private': 'recovery'})
    records = {pid: {'resource_type': 'project', 'resource_id': pid, 'title': pid}}
    for kind, projector in [('article', article), ('report', report), ('deliverable', deliverable)]:
        doc = docs[kind]
        records[doc['resource_id']] = projector.project(doc, adapter='resource_registry')
    with portal_database(schema=resource_database_schema()).transaction() as conn:
        for identity, record in records.items():
            record['extension'] = {'kept': [None, False, 0]}
            conn.execute("INSERT INTO resource_index_records(resource_id, adapter, record_json) VALUES (%s,%s,%s)",
                         (identity, 'resource_registry', Jsonb(record)))

    def resolve(ids):
        return candidates.candidate('resolve_many', {'addresses': ids})['results']

    assert candidates.candidate('GetProject', {'project_id': pid})['project'] == records[pid]
    assert [r['result']['resource'] for r in resolve([aid, rid, did, aid])] == [records[i] for i in (aid, rid, did, aid)]
    for identity, record in records.items():
        page = candidates.candidate('SearchResources', {'resource_type': record['resource_type'], 'q': identity})
        assert page['items'] == [record] and page['total'] == 1
    assert 'source-only' not in json.dumps(records[rid])
    with read_snapshot() as snapshot:
        assert snapshot.read_index(resource_ids=[aid, rid, did]) == {i: records[i] for i in (aid, rid, did)}
        for selector, identity, table in [(select_articles, aid, 'article_registration_records'),
                                           (select_reports, rid, 'report_records')]:
            rows = selector(snapshot, {identity})
            assert set(rows) == {('resource_registry', table)}
            assert [row['document_id'] for row in rows['resource_registry', table]] == [identity]
        selected = select_archive(snapshot, {did})
        assert [r['document_id'] for r in selected['resource_registry', 'deliverable_revision_records']] == [did+'/2']
        with registry.writer('article', 'report', 'deliverable') as w:
            w.delete('article', aid)
            w.put('report', rid, {**docs['report'], 'deleted_at': '2026-01-03'})
            w.put('deliverable', did, {**docs['deliverable'], 'status': 'draft'})
        assert snapshot.read_index(resource_ids=[aid, rid, did]) == {i: records[i] for i in (aid, rid, did)}
    # A stale generic copy can coexist in a transfer window. No fallback by ID.
    with registry.database.transaction() as conn:
        dependencies.prepare_write(conn)
        conn.execute('INSERT INTO registry_documents VALUES (%s,%s,91,%s)', ('article',aid,Jsonb(docs['article'])))
    assert not any(r['ok'] for r in resolve([aid, rid, did]))
    with registry.writer('deliverable', 'deliverable_revisions') as w:
        w.put('deliverable', did, {**docs['deliverable'], 'status': 'published'})
        w.put('deliverable_revisions', did+'/2', {'status': 'draft'})
    assert not resolve([did])[0]['ok']
    with registry.writer('deliverable_revisions') as w:
        w.delete('deliverable_revisions', did+'/2')
    assert not resolve([did])[0]['ok']


@pytest.mark.parametrize('encode', [lambda x: x, json.dumps], ids=['jsonb','text'])
def test_legacy_and_mixed_descriptor_sources(encode):
    records = {k: {'resource_type': k} for k in ('article','report','deliverable','project')}
    def generic(kind, key, doc):
        return {'collection': kind, 'document_id': key, 'document_json': encode(doc)}
    tables = {('resource_registry','registry_documents'): [
        generic('project_registry','projects',{'projects':[{'id':'project'}]}),
        generic('unrelated','projects',{}), generic('article','article',{}), generic('report','report',{}),
        generic('deliverable','deliverable',{'status':'published','revision':1}),
        generic('deliverable_revisions','deliverable/1',{'status':'published'})]}
    source = Source(records,tables)
    assert current_records(source,records) == records
    tables['resource_registry','project_registration_records'] = []
    tables['resource_registry','report_records'] = []
    assert set(current_records(source,records)) == {'article','deliverable'}


@pytest.mark.isolated_storage_shape
def test_offline_project_seed_via_release_dispatch(isolate_portal_databases):
    from psycopg.types.json import Jsonb
    from management_common.directory import dependencies
    from management_common.portal.database import portal_database
    from management_portal.resources.config import resource_database_schema
    from management_portal.distribution.api import dispatch
    from management_portal.resources.registry_store import get_registry_store
    from management_portal.society_service.shared.resource_index_store import install_index_schema
    from tests.support.directory_fixture_support import install_directory_owners

    install_directory_owners()
    install_index_schema()
    registry = get_registry_store()
    identity = 'LegacyProject'
    record = {'resource_type': 'project', 'resource_id': identity, 'title': 'Offline',
              'legacy_extension': {'nested': [1, False, None]}}
    with registry.database.transaction() as conn:
        dependencies.prepare_write(conn)
        conn.execute('ALTER TABLE project_registration_records RENAME TO saved_project_owner')
        conn.execute('INSERT INTO registry_documents VALUES (%s,%s,42,%s)',
                     ('project_registry', 'projects', Jsonb({'projects': [{'id': identity}]})))
    with portal_database(schema=resource_database_schema()).transaction() as conn:
        conn.execute('INSERT INTO resource_index_records(resource_id,adapter,record_json) VALUES (%s,%s,%s)',
                     (identity, 'resource_registry', Jsonb(record)))
    payload = {'operation': 'GetProject', 'arguments': {'project_id': identity}}
    with pytest.raises(PermissionError, match='Login required'):
        dispatch('candidates', payload, '')
    assert dispatch('candidates', payload, 'publisher')['project'] == record
    with registry.database.transaction() as conn:
        conn.execute('ALTER TABLE saved_project_owner RENAME TO project_registration_records')
    with pytest.raises(KeyError, match='Release candidate not found'):
        dispatch('candidates', payload, 'publisher')
