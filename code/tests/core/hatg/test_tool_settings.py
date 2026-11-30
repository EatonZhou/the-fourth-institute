"""User tool setup reuses Resident permission/CAS truth, without Portal-side MCP discovery.

:module: workbench.shell
"""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from management_portal.web import asgi; from management_portal.execution.shared import tool_settings
from management_portal.hatg import routing
from management_portal.hatg.contracts import InstructionContext, InstructionError

RID = 'resident_123456789abc'
CONFIG = {
    'tools': [{'ref': 'tool_111111111111', 'enabled': True, 'required': False}],
    'skills': [{'ref': 'skill_existing', 'enabled': True, 'required': False}]}


@pytest.fixture
def setup(monkeypatch):
    state = {'settings': {'capability_config': deepcopy(CONFIG), 'model': 'existing'}, 'revision': 'r1'}
    calls = []
    def execute(call, context):
        calls.append((call.instruction, deepcopy(call.arguments), context.caller))
        assert call.arguments['resident_id'] == RID
        if call.instruction == 'GetResidentSettings':
            result = {'settings': deepcopy(state['settings']), 'settings_revision': state['revision'],
                      'runtime_settings_resident_id': RID, 'always_provided_tools': [], 'missing_tool_refs': [], 'runtime_settings_access': 'available',
                      'application': {'state': 'next_turn'}}
        else:
            assert call.instruction == 'UpdateResidentSettings'
            if context.caller != 'alice':
                raise InstructionError('instruction.forbidden', 'read only')
            if call.arguments['expected_revision'] != state['revision']:
                raise InstructionError('instruction.conflict', 'stale configuration')
            assert set(call.arguments['changes']) == {'capability_config'}
            state['settings'].update(deepcopy(call.arguments['changes']))
            state['revision'] = 'r2'
            result = {'settings': deepcopy(state['settings']), 'settings_revision': state['revision']}
        return SimpleNamespace(raise_for_error=lambda: result)
    monkeypatch.setattr(routing, 'execute', execute)
    monkeypatch.setattr(tool_settings, '_can_edit', lambda caller, rid: caller == 'alice')
    monkeypatch.setattr(asgi, '_instruction_principal', lambda request: ('alice', 'web'))
    monkeypatch.setattr(asgi, '_same_origin', lambda request: True)
    client = TestClient(Starlette(routes=[route for route in asgi.app.routes
        if route.path.startswith('/api/tool-settings')]))
    return client, state, calls


def test_catalog_is_passive_and_resident_view_never_opens_mcp(setup, monkeypatch):
    client, state, calls = setup
    assert client.get('/api/tool-settings').json() == {}
    assert calls == []
    view = client.get('/api/tool-settings', params={'resident_id': RID}).json()
    assert view['resident']['capability_config'] == CONFIG
    assert view['resident']['can_edit'] is True
    assert len(calls) == 1 and state['revision'] == 'r1'


def test_save_is_conditioned_on_the_existing_revision_and_preserves_other_settings(setup):
    client, state, calls = setup
    config = deepcopy(CONFIG)
    config['tools'].append({'ref': 'tool_222222222222', 'enabled': True, 'required': False})
    payload = {'resident_id': RID, 'expected_revision': 'r1', 'capability_config': config}
    saved = client.put('/api/tool-settings', json=payload)
    assert saved.status_code == 200, saved.text
    assert saved.json()['settings_revision'] == 'r2'
    assert state['settings']['model'] == 'existing'
    assert state['settings']['capability_config']['skills'] == CONFIG['skills']
    assert client.put('/api/tool-settings', json=payload).status_code == 409
    assert client.put('/api/tool-settings', json=payload | {'expected_revision': ''}).status_code == 400
    assert client.put('/api/tool-settings', json=payload | {'caller': 'admin'}).status_code == 400


def test_discovery_service_and_http_entry_are_removed(setup):
    client, state, calls = setup
    assert not hasattr(tool_settings, 'discover')
    assert client.post('/api/tool-settings/discover',
                       json={'resident_id': RID, 'ref': 'tool_123456789abc'}).status_code == 404
    assert not calls and state['revision'] == 'r1'


def test_read_only_user_cannot_save_tools(setup, monkeypatch):
    client, state, _ = setup
    monkeypatch.setattr(asgi, '_instruction_principal', lambda request: ('reader', 'web'))
    assert client.get('/api/tool-settings', params={'resident_id': RID}).json()['resident']['can_edit'] is False
    assert client.put('/api/tool-settings', json={'resident_id': RID, 'expected_revision': 'r1',
        'capability_config': CONFIG}).status_code == 403
    assert state['revision'] == 'r1' and state['settings']['capability_config'] == CONFIG


def test_authentication_origin_and_arguments_remain_required(setup, monkeypatch):
    client, state, _ = setup
    payload = {'resident_id': RID, 'expected_revision': 'r1', 'capability_config': CONFIG}
    assert client.get('/api/tool-settings?resident_id=not-a-resident').status_code == 400
    monkeypatch.setattr(asgi, '_same_origin', lambda request: False)
    assert client.put('/api/tool-settings', json=payload).status_code == 403
    monkeypatch.setattr(asgi, '_instruction_principal', lambda request: ('', ''))
    assert client.get('/api/tool-settings').status_code == 401
    assert client.put('/api/tool-settings', json=payload).status_code == 401
    assert state['revision'] == 'r1'


@pytest.mark.parametrize('runtime_id', ['resident_abcdef123456', ''])
def test_facade_tool_view_names_runtime_target_and_never_discovers_as_facade(monkeypatch, runtime_id):
    permission_targets = []
    stored = {'settings': {'capability_config': deepcopy(CONFIG)} if runtime_id else {},
              'settings_revision': 'router-r1' if runtime_id else '',
              'runtime_settings_resident_id': runtime_id,
              'always_provided_tools': [], 'missing_tool_refs': [], 'runtime_settings_access': 'available' if runtime_id else 'unavailable'}
    monkeypatch.setattr(tool_settings, '_call', lambda *a: stored)
    monkeypatch.setattr(tool_settings, '_can_edit',
                        lambda caller, rid: permission_targets.append(rid) or True)
    context = InstructionContext(caller='alice', entry='web')
    view = tool_settings.view(context, RID)['resident']
    assert view['resident_id'] == RID
    assert view['runtime_settings_resident_id'] == runtime_id
    assert view['can_edit'] == bool(runtime_id)
    assert permission_targets == ([runtime_id] if runtime_id else [])


def test_lazy_tool_panel_has_a_public_static_route():
    from pathlib import Path
    from urllib.parse import urlparse
    from management_portal.web.http_public_pages import PublicPagesHttp

    pages = PublicPagesHttp.__new__(PublicPagesHttp)
    pages.root = Path(asgi.__file__).parent
    pages.serve_static = lambda request, path, content_type: (path.read_text(), content_type)
    route = next(row for row in pages.routes() if row.path == '/static/portal_tool_settings.js')
    text, content_type = route.handler(None, urlparse(route.path), None)
    assert 'PortalToolSettings' in text and 'javascript' in content_type
