"""
:module: resident.identity
"""
from types import SimpleNamespace

import pytest

from management_portal.execution.resident.capability_settings import normalize_capability_config
from management_portal.execution.resident.tool_settings_projection import tool_settings_projection
from management_portal.resources import tool_store
from management_portal.execution.shared import tool_settings

TOOL = 'tool_0123456789ab'
HATG = 'tool_222222222222'


def test_normalize_config_drops_schema_preserves_skill_and_empty_selection():
    skill = {'ref': 'skill_333333333333', 'enabled': False, 'required': False}
    raw = {'schema': 'ignored', 'tools': [{'ref': TOOL, 'capabilities': []}], 'skills': [skill]}
    assert normalize_capability_config(raw) == {'tools': [{'ref': TOOL, 'enabled': True, 'required': False,
                                                           'capabilities': []}], 'skills': [skill]}


@pytest.mark.parametrize('raw', [
    {'tools': [{'ref': TOOL}, {'ref': TOOL}]}, {'tools': [{'ref': 'missing-id'}]},
    {'mcp': []}, {'tools': [{'ref': TOOL, 'capabilities': ['echo', 'echo']}]},
])
def test_reject_invalid_tool_configuration(raw):
    with pytest.raises(ValueError):
        normalize_capability_config(raw)


def test_projection_reports_deleted_selection_and_preserves_config(monkeypatch):
    monkeypatch.setattr(tool_store, 'get_tool_by_key', lambda key: {'resource_id': HATG, 'title': 'hatg_instruction'})
    def missing(refs):
        assert list(refs) == [TOOL]
        return {}
    monkeypatch.setattr(tool_store, 'get_tools', missing)
    settings = {'capability_config': {'tools': [{'ref': TOOL}], 'skills': []}}
    assert tool_settings_projection(settings) == {
        'always_provided_tools': [{'ref': HATG, 'name': 'hatg_instruction'}], 'missing_tool_refs': [TOOL]}
    assert settings['capability_config']['tools'] == [{'ref': TOOL}]


def test_settings_panel_reads_effective_owner_and_metadata(monkeypatch):
    rid = 'resident_333333333333'
    router = 'resident_444444444444'
    metadata = {'always_provided_tools': [{'ref': HATG, 'name': 'hatg_instruction'}], 'missing_tool_refs': [TOOL]}
    def call(name, arguments, context):
        assert name == 'GetResidentSettings' and arguments == {'resident_id': rid}
        return {'settings': {'capability_config': {'tools': [{'ref': TOOL}]}}, 'runtime_settings_resident_id': router,
                'settings_revision': 'r1', 'runtime_settings_access': 'available', **metadata}
    monkeypatch.setattr(tool_settings, '_call', call)
    monkeypatch.setattr(tool_settings, '_can_edit', lambda caller, target: target == router)
    result = tool_settings.view(SimpleNamespace(caller='alice'), rid)
    assert result['resident']['can_edit'] and result['resident']['settings_revision'] == 'r1'
    assert result['resident']['always_provided_tools'] == metadata['always_provided_tools']
    assert result['missing_tool_refs'] == [TOOL]
    assert result['resident']['capability_config']['tools'][0]['ref'] == TOOL


@pytest.mark.parametrize("target", ["", "resident_333333333333"])
def test_isa_reads_actual_target_and_omits_schema(monkeypatch, target):
    from management_portal.society_service.isa import residents
    def lookup(key):
        assert target and key == "builtin:hatg_instruction"
        return {"resource_id": HATG, "title": "hatg_instruction"}
    monkeypatch.setattr(tool_store, "get_tool_by_key", lookup)
    raw = {"capability_config": {"schema": "ignored", "tools": [], "skills": []}} if target else {}
    result = residents._runtime_settings_result({"runtime_settings": raw, "runtime_settings_resident_id": target}, "sample_admin")
    if target:
        assert result["settings"]["capability_config"] == {"tools": [], "skills": []}
        assert result["always_provided_tools"][0]["ref"] == HATG
    else:
        assert result["settings"] == {}
        assert result["always_provided_tools"] == []


def test_projection_batches_tool_reads_and_refreshes_missing_refs(monkeypatch):
    from management_common.postgres.database import PostgresConnection
    from management_portal.resources.registry_store import get_registry_store
    from management_portal.execution.resident.tool_settings_projection import validate_selected_tools

    store = get_registry_store()
    refs = [f'tool_{i:012x}' for i in range(100, 108)]
    with store.writer(tool_store.COLLECTION) as writer:
        writer.put(tool_store.COLLECTION, HATG,
                   {'resource_id': HATG, 'title': 'hatg_instruction', 'tool_key': 'builtin:hatg_instruction'})
        for ref in refs:
            writer.put(tool_store.COLLECTION, ref, {'resource_id': ref, 'title': ref, 'mount': {'type': 'mcp'}})
    queries = []
    execute = PostgresConnection.execute
    def counted(self, statement, parameters=None, **kwargs):
        if str(statement).lstrip().upper().startswith('SELECT'):
            queries.append(str(statement))
        return execute(self, statement, parameters, **kwargs)
    monkeypatch.setattr(PostgresConnection, 'execute', counted)
    counts = []
    for size in (0, 1, 8):
        queries.clear()
        result = tool_settings_projection({'capability_config': {'tools': [{'ref': r} for r in refs[:size]]}})
        assert result['missing_tool_refs'] == []
        counts.append(len(queries))
    assert counts == [1, 2, 2]
    print('TOOL_SELECT_BUDGET', counts)
    missing = ['tool_999999999999', 'tool_888888888888']
    selected = [{'ref': ref} for ref in [missing[0], refs[0], missing[1]]]
    # The capability owner publishes selections in canonical ref order.
    assert tool_settings_projection({'capability_config': {'tools': selected}})['missing_tool_refs'] == [missing[1], missing[0]]
    validate_selected_tools(selected, selected)
    with pytest.raises(ValueError, match='no longer exists'):
        validate_selected_tools(selected, [])
    with pytest.raises(ValueError, match='Only builtin'):
        validate_selected_tools([{'ref': refs[0], 'capabilities': []}], [])
    with pytest.raises(ValueError, match='always provided'):
        validate_selected_tools([{'ref': HATG}], [])
    queries.clear()
    with pytest.raises(ValueError):
        tool_store.get_tools([refs[0], 'resident_123456789abc'])
    assert not queries
