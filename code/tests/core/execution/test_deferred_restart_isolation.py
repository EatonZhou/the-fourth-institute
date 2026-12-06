"""A deferred migration must not stop another Resident's recovery scan.

:module: platform.core
"""
from dataclasses import replace
import secrets

import pytest

from management_portal.execution.contracts import SessionOptions
from management_portal.society_service.resident import deferred_restart as resident_deferred_restart
from tests.support.quota_wait_restart_handoff_test_support import execution, resident, RID


def test_stateless_input_is_not_a_session_handoff(execution):
    scheduler, service, request, args = execution
    stateless = replace(request, execution_id='execution-' + secrets.token_hex(12),
                        session=SessionOptions(mode='stateless'))
    scheduler.submit(stateless)
    before = scheduler.snapshot(stateless.execution_id)
    result = service.withdraw_unstarted(stateless.execution_id, **args)
    assert result['withdrawn'] is False
    assert scheduler.snapshot(stateless.execution_id) == before


def test_another_persistent_binding_remains_rejected(execution):
    scheduler, service, request, args = execution
    other = replace(request, execution_id='execution-' + secrets.token_hex(12),
                    session=SessionOptions(mode='persistent', binding_id='resident:other'))
    scheduler.submit(other)
    before = scheduler.snapshot(other.execution_id)
    with pytest.raises(ValueError, match='execution binding changed'):
        service.withdraw_unstarted(other.execution_id, **args)
    assert scheduler.snapshot(other.execution_id) == before


def test_one_failed_handoff_does_not_starve_the_next_resident(resident, monkeypatch):
    store, repo, operations, original, native = resident
    advance = resident_deferred_restart.advance
    first = {'resident_id': 'resident_000000000000',
             'session_restart': {'deferred': {'phase': 'waiting', 'request_id': 'isolated'}}}
    def unavailable(record):
        if record['resident_id'] == first['resident_id']:
            raise ConnectionError('withdrawal receipt unavailable')
        return advance(record)
    monkeypatch.setattr(resident_deferred_restart, 'advance', unavailable)
    from management_portal.society_service.resident import record_domain
    monkeypatch.setattr(record_domain, 'find_resident',
                        lambda rid: first if rid == first['resident_id'] else store.resident_record(rid))
    with pytest.raises(ConnectionError, match='withdrawal receipt unavailable'):
        resident_deferred_restart.run('isolated:' + first['resident_id'],
                                     {'resident_id': first['resident_id'], 'request_id': 'isolated'})
    resident_deferred_restart.run(original['request_id'] + ':' + RID,
                                 {'resident_id': RID, 'request_id': original['request_id']})
    current = store.resident_record(RID)['session_restart']
    assert current['restart_id'] == original['restart_id']
    assert current['status'] == 'completed' and current['configuration_only']
    assert not current.get('deferred') and not operations
    assert first['session_restart']['deferred'] == {'phase': 'waiting', 'request_id': 'isolated'}
