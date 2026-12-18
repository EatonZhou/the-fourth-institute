"""4503 synthetic indexed papers, temporary PostgreSQL and real text-preview I/O.

:module: resource.index-search
"""
import json
import time

from management_portal.features.paper import library as paper_library, search as paper_search, store as paper_store
from management_portal.society_service.shared.resource_index_store import IndexStore
from management_portal.resources.resource_index_records import ChangeSet, resource_record


def test_structured_search_avoids_rejected_document_reads(tmp_path, monkeypatch):
    analysis = tmp_path / 'synthetic-analysis.md'
    analysis.write_text(('synthetic data only\n' * 250) + 'NEEDLE中文', encoding='utf-8')
    store = IndexStore()
    records = [resource_record(resource_id=f'paper_{i:012x}', resource_type='paper',
        adapter='paper', title=f'Title {i:06}', attributes={
            'year': '2026' if i < 3 else '2025', 'venue': 'Synthetic',
            'has_pdf': False, 'has_analysis': True, 'has_summary': False,
            'analysis_path': str(analysis)}) for i in range(4503)]
    keyword_text = analysis.read_text(encoding='utf-8').casefold()
    for record in records:
        record['_paper_keyword_text'] = keyword_text
    store.apply(ChangeSet(adapter='paper', upserts=tuple(records)))
    # ResourceIndex's existing authorization phase stays before pagination/filtering.
    acl_batches = []
    def hidden(actor, rows):
        assert actor == 'fixture_reader'
        acl_batches.append(len(rows))
        return {records[0]['resource_id']}
    monkeypatch.setattr('management_portal.society_service.lineage.access_policy.hidden_private_ids', hidden)
    monkeypatch.setattr('management_portal.society_service.shared.resource_index_store.readable_flags', lambda rows, actor: [True] * len(rows))
    queries = []
    original_query = store.query
    def query(**kwargs):
        value = original_query(**kwargs)
        queries.append(len(value['resources']))
        return value
    monkeypatch.setattr(store, 'query', query)
    monkeypatch.setattr(paper_search, 'get_resource_service', lambda: store)
    monkeypatch.setattr(paper_store, 'ALLOWED_FILE_ROOTS', (tmp_path,))
    monkeypatch.setattr(paper_library.paper_favorites, 'favorite_ids', lambda actor: [])
    def forbidden(*a, **k): raise AssertionError('unexpected manifest or directory scan')
    monkeypatch.setattr(paper_store.PaperStore, 'manifest_paths', forbidden)
    monkeypatch.setattr(paper_store.metadata, 'directories', forbidden)
    reads = []
    original_preview = paper_search._read_text_preview
    def preview(path, limit):
        text = original_preview(path, limit=limit)
        reads.append(len(text.encode('utf-8')))
        return text
    monkeypatch.setattr(paper_search, '_read_text_preview', preview)
    start = time.perf_counter()
    value = paper_library.list_library({'q': 'needle中文', 'year': '2026',
        'compact': '1', 'rows_only': '1', 'limit': '1', 'offset': '1'}, actor='fixture_reader')
    elapsed_ms = (time.perf_counter() - start) * 1000
    assert [p['id'] for p in value['papers']] == [records[2]['resource_id']]
    assert sum(queries) == 2  # Only authorized candidates for the selected year.
    assert sum(acl_batches) == 3
    print(json.dumps({'indexed': 4503, 'query_calls': len(queries), 'index_rows': sum(queries),
        'text_reads': len(reads), 'text_utf8_bytes': sum(reads), 'elapsed_ms': round(elapsed_ms, 3)}))
    assert not reads


def test_text_casefold_and_unfiltered_search_semantics(monkeypatch):
    """Library 用同一份索引匹配 Unicode、组合过滤条件和收藏，并保持稳定次序。"""
    flags = dict(has_pdf=False, has_analysis=True, has_summary=False)
    records = []
    for index, (title, year, venue, tag) in enumerate([
        ('Straße 中文', '2026', '期刊', 'GPU'),
        ('STRASSE 中文', '2025', 'OTHER', 'CPU'),
        ('Straße 中文', '2026', '期刊', 'CPU'),
    ]):
        row = resource_record(resource_id=f'paper_{index:012x}', resource_type='paper', adapter='paper',
                              title=title, attributes=dict(flags, year=year, venue=venue, tags=[tag]))
        row['_paper_keyword_text'] = paper_search._paper_search_text({**row['attributes'], 'title': title})
        records.append(row)
    first, second, third = [row['resource_id'] for row in records]
    store = IndexStore()
    store.apply(ChangeSet(adapter='paper', upserts=tuple(records)))
    monkeypatch.setattr(paper_search, 'get_resource_service', lambda: store)
    monkeypatch.setattr('management_portal.society_service.shared.resource_index_store.readable_flags',
                        lambda rows, actor: [True] * len(rows))
    monkeypatch.setattr(paper_library.paper_favorites, 'favorite_ids', lambda *a, **kw: [first, second, third])

    def select(**params):
        result = paper_library.list_library({'compact': '1', 'rows_only': '1', **params}, actor='alice')
        return [paper['id'] for paper in result['papers']]

    assert select(q='strasse 中文') == [third, first, second]
    assert select(q='strasse 中文', favorite='1') == [third, first, second]
    assert select(q='strasse', year='2026', tag='gpu') == [first]
    assert select(q='missing', year='2026') == []
    assert select(year='2025', venue='other', analysis='ready', favorite='1') == [second]
