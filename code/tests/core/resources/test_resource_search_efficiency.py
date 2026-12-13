"""Request-local selection reuse must preserve live projection and authorization.

:module: resource.service
"""
from unittest.mock import Mock

from management_portal.resources import query as search
from management_portal.resources.contracts import ResourceQuery


def record(identifier='skill_0123456789ab', title='needle'):
    return {'resource_id': identifier, 'resource_type': 'skill', 'title': title,
            'summary': '', 'attributes': {'status': 'active'}, 'facets': []}


def test_selection_scores_once_and_ranking_keeps_order_total_and_offset(monkeypatch):
    rows = [record(), record('skill_1123456789ab', 'needle suffix'),
            record('skill_2123456789ab', 'absent')]
    query = ResourceQuery(q='needle', actor='reader', limit=1, offset=1)
    policy = Mock()
    policy.readable_ids.return_value = {r['resource_id'] for r in rows}
    expected = search.query_records(rows, query, access_policy=policy)
    original = search._score
    scored = Mock(wraps=original)
    monkeypatch.setattr(search, '_score', scored)
    scores = {}
    selected = search.filter_query_candidates(rows, query, scores=scores)
    assert scored.call_count == 3
    # No repeated actor-independent filter or scoring during ranking.
    monkeypatch.setattr(search, '_matches_query', Mock(side_effect=AssertionError('duplicate filter')))
    actual = search.query_records(selected, query, access_policy=policy, _filtered_scores=scores)
    assert actual == expected
    assert scored.call_count == 3


def test_projection_is_rescored_and_permission_is_not_cached(monkeypatch):
    rows = [record(), record('skill_1123456789ab', 'needle suffix')]
    query = ResourceQuery(q='needle', actor='reader')
    early = search.prefilter_query_candidates(rows, query)
    projected = [{**early[0], 'title': 'no match'},
                 {**early[1], 'title': 'needle'}]
    scores = {}
    selected = search.filter_query_candidates(projected, query, scores=scores)
    assert selected == [projected[1]]
    policy = Mock()
    policy.readable_ids.return_value = {projected[1]['resource_id']}
    result = search.query_records(selected, query, access_policy=policy, _filtered_scores=scores)
    assert result['resources'][0]['score'] == 1000
    policy.readable_ids.return_value = set()
    assert search.query_records(selected, query, access_policy=policy, _filtered_scores=scores)['total'] == 0
    assert policy.readable_ids.call_count == 2


def test_store_keeps_page_permission_revalidation(monkeypatch):
    from management_portal.society_service.shared import resource_index_store
    page = [record()]
    checker = Mock(side_effect=[[True], [False]])
    monkeypatch.setattr(resource_index_store, 'readable_flags', checker)
    store = object.__new__(resource_index_store.IndexStore)
    assert store._with_current_capabilities(page, 'reader')[0]['capabilities']['read']
    assert not store._with_current_capabilities(page, 'reader')[0]['capabilities']['read']
    assert checker.call_count == 2


def test_single_pass_input_exact_id_precedes_filters_and_denied_rows_do_not_fill_pages():
    rows = [record(f'skill_{i:012x}', f'title {i:02}') for i in range(12)]
    target = rows[2]['resource_id']
    rows[0]['title'] = target
    exact = ResourceQuery(q=target)
    assert search.prefilter_query_candidates(iter(rows), exact) == [rows[2]]
    rows[2]['attributes']['status'] = 'archived'
    query = ResourceQuery.from_kwargs({'statuses': ['active'], 'offset': 1, 'limit': 2})
    selected = search.filter_query_candidates(iter(rows), query)
    policy = Mock()
    policy.readable_ids.return_value = {r['resource_id'] for r in rows[1::2]}
    result = search.query_records(iter(selected), query, access_policy=policy)
    assert result['total'] == 6
    assert [r['title'] for r in result['resources']] == ['title 03', 'title 05']


def test_late_exact_id_discards_text_scores_even_if_filtered_or_denied():
    target = 'skill_0123456789ab'
    rows = [record('skill_1123456789ab', target), {**record(), 'search_terms': ['other']},
            record('skill_2123456789ab', target)]
    scores = {}
    query = ResourceQuery(q=target)
    assert search.filter_query_candidates(iter(rows), query, scores=scores) == [rows[1]]
    assert scores == {id(rows[1]): 1000}
    policy = Mock()
    policy.readable_ids.return_value = {rows[0]['resource_id'], rows[2]['resource_id']}
    assert search.query_records(rows, query, access_policy=policy)['total'] == 0
    scores = {}
    archived = ResourceQuery.from_kwargs({'q': target, 'statuses': ['archived']})
    assert search.filter_query_candidates(iter(rows), archived, scores=scores) == []
    assert not scores


def test_out_of_range_page_counts_without_sorting():
    class NoTitle(dict):
        def get(self, key, default=None):
            assert key != 'title'
            return super().get(key, default)

    rows = [NoTitle(record(f'skill_{i:012x}')) for i in range(4)]
    policy = Mock()
    policy.readable_ids.return_value = {rows[0]['resource_id'], rows[2]['resource_id']}
    result = search.query_records(rows, ResourceQuery(offset=4), access_policy=policy)
    assert result['resources'] == [] and result['total'] == 2


def test_keyword_exact_score_and_unrequested_metadata_stop_at_the_match():
    class Unused(list):
        def __iter__(self):
            raise AssertionError("unrequested metadata was scanned")

    class Terms(list):
        def __iter__(self):
            yield "unrelated"
            yield "Needle"
            raise AssertionError("scoring continued past the maximum")

    row = {**record(), 'facets': Unused(['skill']), 'attributes': {'project_ids': Unused(['P'])},
           'search_terms': Terms()}
    query = ResourceQuery(q='needle')
    early = search.prefilter_query_candidates([row], query)
    scores = {}
    assert search.filter_query_candidates(early, query, scores=scores) == [row]
    assert scores[id(row)] == 1000
    # Summary-only words still cannot select an item or short-circuit scoring.
    other = {**record(title='resource'), 'summary': 'Needle', 'search_terms': ['Needle', 'Needle suffix']}
    assert 0 < search._score(other, 'needle') < 1000
