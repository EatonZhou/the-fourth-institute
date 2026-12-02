"""A delivered input executes with the Resident's own permission preset.

:module: resident.identity
"""
import pytest

from management_portal.execution.resident import runtime_settings as resident_runtime_settings
from management_portal.execution.native.options import CodexOptions, KimiOptions
from management_portal.society_service.resident import access as resident_access, execution_domain as resident_execution_domain, runtime_domain as resident_runtime_domain
from tests.support.resident_execution_test_support import resident_record
from tests.support.runtime_capability_contract_test_support import _Invocation, _Request


@pytest.mark.parametrize('preset', ['ask', 'auto-review', 'full-access'])
def test_sender_does_not_change_resident_execution_permissions(resident_record, monkeypatch, preset):
    settings = resident_runtime_domain.read_resident_runtime_settings(resident_record)
    resident_runtime_domain.write_resident_runtime_settings(resident_record, {**settings, 'permission_preset': preset})
    monkeypatch.setattr(resident_access, 'has_resident_workspace_authority', lambda *_a, **_k: False)
    requests = [resident_execution_domain._build_resident_execution_request(resident_record, {
        'actor': actor, 'execution_id': 'sender-permission-test', 'user_message_id': 'sender-permission-input',
        'message': 'continue',
    }) for actor in ['CASE-A', 'CASE-B', 'resident_111111111111']]
    prepared = [CodexOptions().prepare(_Invocation(_Request(r.runtime_options))).request.runtime_options for r in requests]
    for request, options in zip(requests, prepared):
        assert request.permission_profile == 'owner'
        assert request.runtime_options['is_owner'] is True
        assert request.runtime_options['runtime_settings']['permission_preset'] == preset
        for key in ['permissions', 'sandbox', 'sandbox_policy', 'approval_policy', 'approvals_reviewer']:
            assert options.get(key) == prepared[0].get(key)


@pytest.mark.parametrize('preset,mode', [('manual','manual'), ('full-access','yolo')])
def test_kimi_tools_follow_resident_configuration_not_sender(preset, mode):
    settings = {'permission_preset': preset, 'allow_subagents': False}
    calls = [_Invocation(_Request({'runtime_settings': settings, 'is_owner': owner, 'allow_subagents': False}))
             for owner in [True, False]]
    options = [KimiOptions().prepare(call).request.runtime_options for call in calls]
    assert options[0]['tools'] == options[1]['tools']
    assert {'Write', 'Bash', 'Edit'} <= set(options[1]['tools'])
    assert options[1]['permission_mode'] == mode
    assert not {'Agent', 'AgentSwarm'} & set(options[1]['tools'])


def test_derived_settings_do_not_consult_caller_authority(monkeypatch):
    monkeypatch.setattr(resident_access, 'has_resident_workspace_authority',
                        lambda *_a, **_k: pytest.fail('sender is not the execution principal'))
    settings = resident_runtime_settings.normalize_settings({'permission_preset': 'full-access'})
    derived = resident_runtime_domain.derived_resident_runtime_defaults(
        {}, {}, actor='unrelated-sender', base_runtime_settings=settings)
    assert derived['permission_preset'] == 'full-access'
    assert set(derived).isdisjoint(resident_runtime_settings.DERIVED_PERMISSION_FIELDS)
    native = CodexOptions().prepare(_Invocation(_Request({'runtime_settings': derived}))).request.runtime_options
    assert native['sandbox'] == 'danger-full-access'
    assert native['approval_policy'] == 'never'


@pytest.mark.parametrize('preset,enabled', [('portal-tools-only', False), ('full-access', True)])
def test_antigravity_session_tools_follow_preset_for_every_sender(resident_record, monkeypatch, preset, enabled):
    from management_portal.society_service.resident import execution_engine_domain as resident_execution_engine_domain
    settings = resident_runtime_domain.read_resident_runtime_settings(resident_record)
    monkeypatch.setattr(resident_runtime_domain, 'read_resident_runtime_settings',
                        lambda *_: {**settings, 'permission_preset': preset})
    monkeypatch.setattr(resident_execution_engine_domain, 'resident_execution_request_backend', lambda *_: 'antigravity')
    monkeypatch.setattr(resident_access, 'has_resident_workspace_authority', lambda *_a, **_k: False)
    observations = []
    from management_portal.execution.providers.antigravity.backend import AntigravityOptions
    def observe(adapter, read_binding, route, settings, *, cwd=None):
        observations.append(adapter.native_options({}, settings)['native_tools_enabled'])
        return {}
    monkeypatch.setattr(AntigravityOptions, 'prepare_session_reset', observe)
    request = resident_execution_domain._build_resident_execution_request(resident_record, {
        'actor': 'CASE-B', 'execution_id': 'anti-sender', 'user_message_id': 'anti-sender-input', 'message': 'continue',
    })
    assert observations == [enabled]
    assert request.permission_profile == 'owner'
