"""Installed authorization is mandatory in every release."""
import pytest

from management_portal.distribution.features import resolve_features


@pytest.mark.parametrize('intent', [None, True, False])
def test_authorization_has_no_disable_switch(intent):
    snapshot = {'feature_states': {'permission_system': {'included': False, 'default_enabled': intent}}}
    result = resolve_features(snapshot)
    assert 'permission_system' in result['included_features']
    assert result['states']['permission_system']['default_applicable'] is False
    assert all(action['id'] != 'permission_system' for action in result['initialization']['actions'])


def test_new_release_drops_retired_harness_choice_without_changing_saved_selection():
    snapshot = {'feature_states': {'harness_recording': {'included': True, 'default_enabled': True}}}
    result = resolve_features(snapshot)
    assert 'harness_recording' not in result['states']
    assert 'harness_recording' not in result['included_features']
    assert all(action['id'] != 'harness_recording' for action in result['initialization']['actions'])
    assert snapshot['feature_states']['harness_recording'] == {'included': True, 'default_enabled': True}
