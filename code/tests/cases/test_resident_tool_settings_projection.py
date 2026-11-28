from types import SimpleNamespace

import pytest

from management_portal.execution.resident_capability_settings import normalize_capability_config
from management_portal.execution.resident_tool_settings_projection import tool_settings_projection
from management_portal.resources import tool_store
from management_portal import tool_settings

TOOL = 'tool_0123456789ab'
HATG = 'tool_222222222222'


def test_normalize_config_drops_schema_preserves_skill_and_empty_selection():
    skill = {'ref': 'skill_333333333333', 'enabled': False, 'required': False}
    raw = {'schema': 'ignored', 'tools': [{'ref': TOOL, 'capabilities': []}], 'skills': [skill]}
    assert normalize_capability_config(raw) == {'tools': [{'ref': TOOL, 'enabled': True, 'required': False,
                                                           'capabilities': []}], 'skills': [skill]}


@pytest.mark.parametrize('raw', [
    {'tools': [{'ref': TOOL}, {'ref': TOOL}]}, {'tools': [{'ref': 'application:lookup'}]},
    {'mcp': []}, {'tools': [{'ref': TOOL, 'capabilities': ['echo', 'echo']}]},
])
def test_reject_invalid_tool_configuration(raw):
    with pytest.raises(ValueError):
        normalize_capability_config(raw)


def test_projection_reports_deleted_selection_and_preserves_config(monkeypatch):
    monkeypatch.setattr(tool_store, 'get_tool_by_key', lambda key: {'resource_id': HATG, 'title': 'hatg_instruction'})
    def missing(ref):
        assert ref == TOOL
        raise KeyError(ref)
    monkeypatch.setattr(tool_store, 'get_tool', missing)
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
        assert target and key == "portal:hatg_instruction"
        return {"resource_id": HATG, "title": "hatg_instruction"}
    monkeypatch.setattr(tool_store, "get_tool_by_key", lookup)
    raw = {"capability_config": {"schema": "ignored", "tools": [], "skills": []}} if target else {}
    result = residents._runtime_settings_result({"runtime_settings": raw, "runtime_settings_resident_id": target})
    if target:
        assert result["settings"]["capability_config"] == {"tools": [], "skills": []}
        assert result["always_provided_tools"][0]["ref"] == HATG
    else:
        assert result["settings"] == {}
        assert result["always_provided_tools"] == []
