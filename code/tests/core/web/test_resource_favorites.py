"""Resource bookmarks share storage and always recheck access at read/open.

:module: resource.service
"""
from unittest.mock import Mock

import pytest

from management_portal.identity import presentation_store; from management_portal.resources import resource_favorites as favorites

A = 'decision_0123456789ab'
B = 'workspace_1123456789ab/file/notes.md'
P = 'paper_2123456789ab'


@pytest.mark.parametrize('target', [A, 'article_4123456789ab'])
def test_persistence_isolation_dedup_and_existing_paper_bookmarks(target):
    reference = Mock(side_effect=lambda address, actor: {'title': 'Readable', 'url': '/r/' + address})
    for address in (target, B, target, P):
        favorites.set_favorite('alice', address, True, reference)
    favorites.set_favorite('bob', B, True, reference)
    assert favorites.addresses('alice') == [target, B, P]
    assert favorites.addresses('bob') == [B]
    assert presentation_store.favorite_ids('alice', 'paper') == [P]
    references = Mock(return_value=[{'status': 'available', 'reference': reference(a, 'alice')} for a in (target, B, P)])
    assert len(favorites.list_favorites('alice', references)['items']) == 3
    references.assert_called_once_with([target, B, P], 'alice')
    favorites.set_favorite('alice', P, False, reference)
    assert presentation_store.favorite_ids('alice', 'paper') == []
    presentation_store.set_favorite('alice', 'workbench', 'workbench_3123456789ab', True)
    assert 'workbench_3123456789ab' in favorites.addresses('alice')
    favorites.set_favorite('alice', 'workbench_3123456789ab', False, reference)
    assert presentation_store.favorite_ids('alice', 'workbench') == []


@pytest.mark.parametrize('target', [A, 'article_4123456789ab'])
def test_revalidation_does_not_leak_old_metadata_and_removal_needs_no_access(target):
    reference = Mock(return_value={'title': 'Private title'})
    favorites.set_favorite('alice', target, True, reference)
    reference.side_effect = PermissionError('denied')
    references = Mock(return_value=[{'status': 'denied'}])
    assert favorites.list_favorites('alice', references)['items'] == [{'address': target, 'status': 'denied'}]
    with pytest.raises(PermissionError):
        favorites.set_favorite('alice', B, True, reference)
    reference.side_effect = AssertionError('removal must not read a resource')
    favorites.set_favorite('alice', target, False, reference)
    assert favorites.addresses('alice') == []
    with pytest.raises(ValueError):
        favorites.set_favorite('alice', A, 'true', reference)
    with pytest.raises(PermissionError):
        favorites.set_favorite('', A, True, reference)


@pytest.mark.parametrize('target', [A, 'article_4123456789ab'])
def test_http_actor_is_from_authentication(monkeypatch, target):
    import json
    import urllib.request
    from management_portal.web import http_auth, web_resources
    from tests.support.resource_portal_routes_test_support import _server
    monkeypatch.setattr(http_auth, '_get_session_username', lambda request: 'alice')
    service = Mock()
    service.reference.side_effect = lambda address, actor: {'address': address, 'title': actor, 'url': '/r/' + address}
    service.references.side_effect = lambda addresses, actor: {'items': [
        {'reference': service.reference(a, actor=actor), 'status': 'available'} for a in addresses]}
    monkeypatch.setattr(web_resources, 'get_resource_service', lambda: service)
    server, thread, origin = _server()
    try:
        request = urllib.request.Request(origin + '/api/resources/favorites',
            data=json.dumps({'address': target, 'favorite': True, 'actor': 'bob'}).encode(), headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(request) as response:
            assert json.load(response)['favorite'] is True
        with urllib.request.urlopen(origin + '/api/resources/favorites') as response:
            assert json.load(response)['items'][0]['title'] == 'alice'
        assert favorites.addresses('bob') == []
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=3)


def test_addresses_use_one_snapshot_and_keep_surface_order(monkeypatch):
    for surface, target in (("paper", P), ("resource", B), ("resource", P),
                            ("lineage", "lineage:lineage_123456789abc"), ("lineage", "project:project_123456789abc")):
        presentation_store.set_favorite("alice", surface, target, True)
    groups = Mock(wraps=presentation_store.favorite_groups)
    monkeypatch.setattr(presentation_store, "favorite_groups", groups)
    monkeypatch.setattr(presentation_store, "favorite_ids", Mock(side_effect=AssertionError("separate reads")))
    assert favorites.addresses("alice") == [B, P, "lineage_123456789abc"]
    groups.assert_called_once()
