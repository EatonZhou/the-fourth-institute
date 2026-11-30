"""Observations validate content without using descriptive tags as gates.

:module: platform.core
"""
import copy
import json
import pytest

from management_portal.society_service.shared import capacity_alerts
from management_portal.execution.providers import provider_transport_diagnostics as transport


def test_capacity_new_state_does_not_relabel_existing_state():
    """容量状态按内容读取、不改输入；推进保留既有序列与发件箱。"""
    sample = {'schema': 'tfi.runtime-capacity.v1', 'observed_at': '2026-01-01T00:00:00Z',
              **{key: {'status': 'unavailable'} for key in ('database', 'disks', 'execution_queue')}}
    kwargs = dict(lineage_id='lineage_test', recipients=[], policy=capacity_alerts.policy_with())
    fresh = capacity_alerts.advance(None, sample, **kwargs)
    assert fresh['schema'] == 'tfi.capacity-alerts.v1'
    old = {**fresh, 'schema': 'archive.capacity-alerts.v1'}
    original = copy.deepcopy(old)
    saved = capacity_alerts.advance(old, sample, **kwargs)
    assert saved == old and saved is not old
    for bad in ({'sequence': True}, {'sequence': -1}, {'metrics': []}, {'outbox': {}}):
        with pytest.raises(ValueError, match='Invalid capacity alert state'):
            capacity_alerts.advance({**old, **bad}, sample, **kwargs)
    assert old == original
    result = capacity_alerts.advance(fresh, sample, **kwargs)
    assert result['schema'] == fresh['schema']
    assert result['sequence'] == fresh['sequence']
    assert result['outbox'] == fresh['outbox']


def test_transport_new_observation_and_legacy_sanitization_keep_privacy():
    """传输观察按实际字段校验；清理敏感字段且不改输入。"""
    observed = []
    observation = transport.ProviderTransportObservation(b'{"prompt":"private"}', 15)
    observation.headers_received(200)
    observation.enter('reading_response_body')
    observation.body_received(b'{"answer":"private"}')
    observation.finish(None, observed.append)
    assert observed[0]['schema'] == 'tfi.provider-transport.v1'
    assert observed[0]['outcome'] == 'completed'
    legacy = {**observed[0], 'schema': 'archive.provider-transport.v1',
              'authorization': 'private', 'response': {**observed[0]['response'], 'body': 'private'}}
    original = copy.deepcopy(legacy)
    legacy_sanitized = transport.sanitize_transport_observation(legacy)
    assert legacy_sanitized is not None
    assert 'private' not in json.dumps(legacy_sanitized)
    current = {**legacy, 'schema': 'tfi.provider-transport.v1'}
    current_original = copy.deepcopy(current)
    sanitized = transport.sanitize_transport_observation(current)
    assert sanitized['schema'] == 'tfi.provider-transport.v1'
    assert 'private' not in json.dumps(sanitized)
    assert legacy == original
    assert current == current_original
    assert legacy_sanitized == sanitized
    for label in ('tfi.provider-transport.v2', None, {'future': 3}):
        assert transport.sanitize_transport_observation({**legacy, 'schema': label}) == sanitized
    for bad in ({'phase': 'unknown'}, {'phase': []}, {'outcome': 'invented'}, {'outcome': None}):
        assert transport.sanitize_transport_observation({**legacy, **bad}) is None
