"""Management-only directory queries share existing registration permissions.

:module: platform.core
"""
from urllib.parse import urlencode, urlparse
import copy

import pytest

from management_portal.web import http_account_directories as http; from management_portal import permission_system
from management_portal.execution.accounts import directory_discovery as discovery, registrations as account_registrations
from management_portal.permission_system.scheme.repository import builtin_documents, installed
from tests.support.permission_test_support import enable, user_fact


@pytest.fixture
def web(monkeypatch):
    permissions = enable(monkeypatch)
    permissions.users('registrar', 'viewer')
    permissions.grant('registrar', '@settings', 'BrowseProviderAccountDirectories')
    permissions.grant('viewer', '@settings', '@read')
    monkeypatch.setattr(http.http_responses, '_serve_json', lambda request, status, body: (status, body))
    monkeypatch.setattr(http.http_responses, '_serve_exception_json', lambda request, exc: (400, {'error': str(exc)}))
    return permissions


def query(value, actor='registrar'):
    return http.account_directories(None, urlparse('/api/management/account-directories?' + value), actor)


def test_http_discovery_excludes_all_registrations_and_requires_directory_permission(web, monkeypatch):
    calls = []
    monkeypatch.setattr(account_registrations, 'registrations', lambda: [{'config': {'account_dir': '/host/used'}}, {'config': {}}, {'config': {'account_dir': '/host/other'}}])
    monkeypatch.setattr(discovery, 'discover', lambda provider, **kw: calls.append((provider, kw)) or {'candidates': [], 'truncated': False, 'warnings': []})
    assert query('action=discover&provider=codex')[0] == 200
    assert calls == [('codex', {'excluded': ['/host/used', '/host/other']})]
    for actor in ('viewer', ''):
        assert query('action=discover&provider=codex', actor)[0] == 403
    assert len(calls) == 1
    web.deny('registrar', '@settings', 'BrowseProviderAccountDirectories')
    assert query('action=discover&provider=codex')[0] == 403


def test_custom_scheme_and_deny_apply_to_directory_browsing(web, monkeypatch, tmp_path):
    implementation = web.implementation
    document = installed(copy.deepcopy(builtin_documents()['default']))
    document.update(scheme_id='directory_http', title='directory HTTP fixture')
    document['instructions']['BrowseProviderAccountDirectories'] = {'a': '@read', 'r': '@settings'}
    implementation.manage('CreatePermissionScheme', {'scheme_id': 'directory_http', 'rules': document}, actor='portal', collect_facts=lambda: [user_fact('viewer')])
    implementation.schemes.activate('directory_http', actor='portal')
    implementation.regenerate([user_fact('viewer')]); implementation.forget()
    web.grant('viewer', '@settings', 'BrowseProviderAccountDirectories')
    for name in ('first', 'second'):
        (tmp_path / name).mkdir()
    arguments = {'action': 'browse', 'path': str(tmp_path), 'limit': 1}
    status, page = query(urlencode(arguments), 'viewer')
    assert status == 200
    assert page['next_cursor']
    web.deny('viewer', '@settings', 'BrowseProviderAccountDirectories')
    arguments['cursor'] = page['next_cursor']
    monkeypatch.setattr(discovery, 'browse', lambda *a, **kw: pytest.fail('denied continuation read filesystem'))
    assert query(urlencode(arguments), 'viewer')[0] == 403


def test_browse_http_can_read_past_both_previous_cutoffs(web, tmp_path):
    tmp_path = tmp_path / "browser"
    tmp_path.mkdir()
    names = [f"directory-{n:04d}" for n in range(513)]
    for name in reversed(names):
        (tmp_path / name).mkdir()
    for n in range(2051):
        (tmp_path / f"data-{n:04d}").touch()
    (tmp_path / "alias").symlink_to(tmp_path / names[0], target_is_directory=True)

    arguments = {"action": "browse", "path": str(tmp_path), "limit": 500}
    actual = []
    for page_number in range(1, 5):
        status, page = query(urlencode(arguments))
        assert status == 200, page
        assert page["path"] == str(tmp_path)
        assert page["truncated"] == bool(page["next_cursor"])
        assert len(page["directories"]) <= 500
        actual.extend(page["directories"])
        if not page["next_cursor"]:
            break
        arguments["cursor"] = page["next_cursor"]
    else:
        pytest.fail("Directory listing did not reach the end")
    assert page_number > 1
    assert actual == [{"name": name, "path": str(tmp_path / name)} for name in names]


@pytest.mark.parametrize('value', [
    'action=other', 'action=discover&provider=codex&path=/tmp',
    'action=browse&path=/tmp&path=/etc', 'action=browse&unexpected=1',
    'action=discover&provider=codex&cursor=one', 'action=discover&provider=codex&limit=1',
    'action=browse&cursor=one&cursor=two', 'action=browse&limit=',
    'action=browse&limit=1.5', 'action=browse&limit=1&limit=2',
])
def test_malformed_queries_are_rejected_before_filesystem(web, monkeypatch, value):
    monkeypatch.setattr(discovery, 'browse', lambda *args, **kwargs: pytest.fail('unexpected browse'))
    monkeypatch.setattr(discovery, 'discover', lambda *args, **kwargs: pytest.fail('unexpected discovery'))
    assert query(value)[0] == 400


def test_directory_instructions_require_a_session_and_http_route_is_protected():
    from management_portal.hatg.catalog import instruction_catalog
    from management_portal.web.http_portal_session import PortalSessionHttp
    catalog = instruction_catalog()
    for name in ('DiscoverProviderAccountDirectories', 'BrowseProviderAccountDirectories'):
        instruction = catalog[name]
        assert instruction.owner == "web" and instruction.page_access == ""
        assert builtin_documents()["default"]["instructions"][name] == {"a": "@manage", "r": "@settings"}
        assert not instruction.mutates
    routes = PortalSessionHttp().routes()
    route = next(r for r in routes if r.path == '/api/management/account-directories')
    assert route.phase == 'protected' and route.method == 'GET'
