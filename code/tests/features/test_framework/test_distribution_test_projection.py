"""One Test Workbench identity and separate presentation/execution boundaries.

:module: workflow.project

:feature: workbench
"""
from copy import deepcopy
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest

from management_portal.distribution import resource_dependencies as deps
from management_portal.distribution.features import resolve_features
from tests.support.distribution_resource_dependencies_test_support import Source, OTHER

TEST_APP = 'workbench_fbfebc527201'


def source():
    value = Source()
    value.data['workbenches', 'apps'].append({'id': TEST_APP, 'builtin': 'test', 'title': 'Renamed title', 'published': 9})
    value.data['workbenches', 'bindings'].append({'app_id': TEST_APP, 'revision': 9, 'alias': 'main', 'lineage_id': OTHER})
    return value


def test_legacy_test_choice_and_real_projection_resolve_one_identity():
    selection = {'feature_states': {'test_view': {'included': True}}, 'projections': [{'id': TEST_APP}]}
    with pytest.raises(ValueError, match='Convert the saved release selection'):
        deps.resolve({'test_view': True}, source())
    before = deepcopy(selection)
    result = deps.resolve(selection, source())
    assert result['valid'] and len(result['projections']) == 1
    projection = result['projections'][0]
    assert projection['id'] == TEST_APP and projection['builtin'] == 'test'
    assert projection['selection_feature'] == 'test_view'
    assert projection['bindings'] == [{'alias': 'main', 'lineage_id': OTHER}]
    assert projection['required_by'] == ['feature_states.test_view', 'manual.projections']
    assert set(result['features']) == {'test_view', 'test_framework'}
    assert selection == before
    for snapshot in [{'feature_states': {'test_view': {'included': True}}}, {'projections': [{'id': TEST_APP}]}]:
        resolution = resolve_features(snapshot, source=source())
        assert {'test_view', 'test_framework'} <= set(resolution['included_features'])
    # Explicit manual selection remains independent of the feature state.
    deselected = {'feature_states': {'test_view': {'included': False}}}
    assert not deps.resolve(deselected, source())['projections']
    deselected['projections'] = [{'id': TEST_APP}]
    assert resolve_features(deselected, source=source())['states']['test_view']['included']


def test_test_projection_does_not_guess_identity_from_title_or_path():
    value = source()
    value.data['workbenches', 'apps'][-1]['builtin'] = 'some-other-app'
    value.data['workbenches', 'apps'][-1].update(title='Test', path='/test')
    result = deps.resolve({'feature_states': {'test_view': {'included': True}}}, value)
    assert not result['valid'] and not result['projections']


@pytest.mark.parametrize("tag", [None, "tfi.release-resource-dependencies.v1", "archive.v999", {"label": 3}])
def test_existing_frozen_v1_keeps_its_original_scope(tag):
    """Frozen content and selected scope are binding; format tags are descriptive."""
    snapshot = {'feature_states': {'test_view': {'included': True}}}
    frozen = deps.resolve(snapshot, source())
    frozen.pop('schema', None)
    if tag is not None:
        frozen['schema'] = tag
    snapshot['resource_dependencies'] = frozen
    original = deepcopy(snapshot)
    saved = deps.frozen_or_resolve(snapshot, source())
    assert saved == frozen and saved is not frozen
    saved['projections'].clear()
    assert snapshot == original
    with pytest.raises(ValueError, match='scope differs'):
        deps.frozen_or_resolve({**snapshot, 'feature_states': {'test_view': {'included': False}}}, source())
    for missing in ('project_principals', 'application_targets', 'projection_resources'):
        malformed = deepcopy(frozen)
        malformed.pop(missing)
        with pytest.raises(ValueError, match='current structure'):
            deps.frozen_or_resolve({**snapshot, 'resource_dependencies': malformed}, source())
    assert snapshot == original


@pytest.mark.parametrize('with_view', [False, True])
def test_test_view_routes_are_independent_from_framework_and_tau(monkeypatch, with_view):
    from management_common.distribution import features as distribution_features
    from management_portal.features import registry as portal_features; from management_portal.web import serve_management_portal as shell
    from management_portal.workbench.store import builtins
    from management_portal.features.test_framework import web
    selected = {'test_framework', 'tau'} | ({'test_view'} if with_view else set())
    monkeypatch.setattr(distribution_features, 'included_features', lambda: selected)
    portal_features.contributions.cache_clear()
    builtins.cache_clear()
    try:
        replies = []
        from management_portal.web import http_portal_pages, http_responses
        monkeypatch.setattr(http_responses, '_serve_json', lambda request, status, body: replies.append((status, body)))
        http_portal_pages.development_native_views(None, urlparse('/development/native-views?view=test'), 'viewer')
        assert replies[-1][0] == (200 if with_view else 404)
        assert ('test' in builtins()) is with_view
        routes = {route.path: route for route in web.routes(shell)}
        assert ('/static/test_page.js' in routes) is with_view
        assert ('/static/test_native_entry.mjs' in routes) is with_view
        # Presentation omission never weakens the framework API's original gate.
        assert routes['/test/api/run'].group == 'test-actor-post'
        assert routes['/test/api/catalog'].group == 'test-actor-get'
        assert any(feature == 'test_framework' for feature, part in portal_features.contributions('application.targets'))
    finally:
        portal_features.contributions.cache_clear()
        builtins.cache_clear()
