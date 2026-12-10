"""Queued, never-claimed input migrates without cancelling its business identity.

:module: platform.core
"""
from __future__ import annotations

from tests.support.quota_wait_restart_handoff_test_support import MID, RID, execution, exercise_deferred_request, exercise_withdrawal_claim_race, exercise_withdrawal_replay, resident
import copy
from types import SimpleNamespace

import pytest
from management_portal.execution.contracts import ExecutionRequest

from management_portal.society_service.resident import backend as resident_backend, deferred_restart as resident_deferred_restart, execution_engine_domain as resident_execution_engine_domain, execution_work as resident_execution_work, input_queue_domain as resident_input_queue_domain, record_domain as resident_record_domain

pytestmark = pytest.mark.usefixtures("registered_execution_defaults")




def test_withdraw_receipt_survives_ack_retention_and_keeps_actor_scope(execution):
    return exercise_withdrawal_replay(execution)




@pytest.mark.parametrize('change', [
    "status='claimed',owner_worker_id='worker'", "attempts=1",
    "checkpoint_json='{\"backend_started\":true}'", "cancel_requested=true",
])
def test_withdraw_refuses_claim_history_checkpoint_and_stop(execution, change):
    scheduler, service, request, args = execution
    with scheduler.changes.connect() as connection:
        connection.execute('UPDATE executions SET ' + change + ' WHERE execution_id=%s', (request.execution_id,))
        connection.commit()
    assert service.withdraw_unstarted(request.execution_id, **args)['withdrawn'] is False
    assert not scheduler.snapshot(request.execution_id)['result'].get('unstarted_handoff')


def test_withdraw_and_real_worker_claim_have_only_one_winner(execution):
    return exercise_withdrawal_claim_race(execution)






def test_original_deferred_request_advances_and_preserves_original_input(resident, execution):
    return exercise_deferred_request(resident, execution)




@pytest.mark.parametrize('resident', ['', 'auto_recover_account', 'retire_account'], indirect=True, ids=['manual-fixed-account', 'automatic-account', 'retiring-healthy-account'])
def test_requested_deferred_switch_preserves_original_input_without_preparation(resident, execution):
    store, repo, operations, original, _ = resident
    scheduler, _, request, _ = execution
    assert not original['model_operation']
    assert repo.input_state(RID, MID)['state'] == 'queued'
    assert not operations
    # No preparation remains active after the configuration and queue are restored.
    assert resident_deferred_restart.advance(store.resident_record(RID)) is False
    current = store.resident_record(RID)
    state = current['session_restart']
    assert state['status'] == 'completed' and state['configuration_only']
    assert state['context_result'] == 'pending_first_input'
    assert state['restart_id'] == original['restart_id']
    assert state['request_id'] == original['request_id']
    assert state['operation_id'] == original['operation_id']
    assert 'pending_handoff' not in state
    assert current['backend'] == 'codex' and current['backend_route_id'] == 'one'
    assert current['intake_open'] and not state.get('deferred') and not operations
    assert scheduler.snapshot(request.execution_id)['status'] == 'cancelled'
    job = resident_execution_work.read(current)
    assert job['user_message_id'] == MID and not job.get('submitted_at')
    assert job['execution_id'] != request.execution_id
    assert job['effective_message'] == 'original input'
    assert [item['user_message_id'] for item in job['queue']] == ['msg_handoff_one', 'msg_handoff_two']
    assert repo.input_state(RID, MID)['state'] == 'queued'


def test_lost_withdraw_reply_is_reconciled_without_terminal_input(resident, execution, monkeypatch):
    store, repo, operations, original, native = resident
    original_withdraw = native.withdraw_unstarted
    def lost(*a, **kw):
        original_withdraw(*a, **kw)
        raise ConnectionError('lost after commit')
    monkeypatch.setattr(native, 'withdraw_unstarted', lost)
    with pytest.raises(ConnectionError, match='lost after commit'):
        resident_deferred_restart.advance(store.resident_record(RID))
    assert repo.input_state(RID, MID)['state'] == 'queued'
    assert not operations
    monkeypatch.setattr(native, 'withdraw_unstarted', original_withdraw)
    assert resident_deferred_restart.advance(store.resident_record(RID)) is False
    current = store.resident_record(RID)
    assert current['session_restart']['status'] == 'completed'
    assert current['session_restart']['restart_id'] == original['restart_id']
    replacement = resident_execution_work.read(current)['execution_id']
    assert resident_deferred_restart.advance(current) is False
    assert resident_execution_work.read(store.resident_record(RID))['execution_id'] == replacement
    assert not operations


def test_finished_original_input_releases_stale_handoff_without_replacing_queue(resident):
    store, repo, _, original, _ = resident
    record = store.resident_record(RID)
    job = resident_execution_work.read(record)
    repo.set_input_state(RID, MID, 'completed')
    store.put_resident_execution_record(RID, {'queue': job['queue']})
    state = record['session_restart']
    deferred = state['deferred']
    deferred['handoff'] = {
        'execution_id': job['execution_id'], 'message_id': MID,
        'replacement_execution_id': 'execution-unused',
    }
    state.update(status='completed', phase='completed', execution_request_id=deferred['payload']['idempotency_key'])
    store.put_resident_record(RID, record)

    assert resident_deferred_restart.cancel(store.resident_record(RID), original['restart_id']) is None
    assert resident_deferred_restart.advance(store.resident_record(RID)) is False
    current = store.resident_record(RID)
    assert current['session_restart']['restart_id'] == original['restart_id']
    assert current['session_restart']['status'] == 'completed'
    assert 'deferred' not in current['session_restart']
    assert repo.input_state(RID, MID)['state'] == 'completed'
    assert [item['user_message_id'] for item in resident_execution_work.read(current)['queue']] == [
        'msg_handoff_one', 'msg_handoff_two',
    ]


@pytest.mark.parametrize(('old_state', 'stopping', 'can_withdraw'), [
    ('completed', False, True),
    ('queued', False, False),
    ('completed', True, False),
])
def test_later_input_can_take_over_handoff_only_after_original_settles(
    resident, execution, old_state, stopping, can_withdraw,
):
    from management_portal.society_service.resident import restart_handoff

    store, repo, _, original, _ = resident
    scheduler, _, request, _ = execution
    record = store.resident_record(RID)
    job = resident_execution_work.read(record)
    next_input, remaining = job['queue']
    next_request = ExecutionRequest.new(
        actor=request.actor, agent_id=RID, prompt='next input preparation',
        service_type=request.service_type, provider=request.provider, operation=request.operation,
        session=request.session,
    )
    scheduler.submit(next_request)
    store.put_resident_execution_record(RID, {
        **next_input, 'execution_id': next_request.execution_id, 'execution_request': next_request.to_payload(),
        'started_at': job['started_at'], 'submitted_at': job['submitted_at'], 'queue': [remaining],
        **({'stop_requested_at': '2026-10-19T00:01:00Z'} if stopping else {}),
    })
    old_handoff = {
        'execution_id': request.execution_id, 'message_id': MID,
        'replacement_execution_id': 'execution-unused', 'operation_id': original['restart_id'],
        'binding_id': 'resident:' + RID,
    }
    record['session_restart']['deferred']['handoff'] = old_handoff
    store.put_resident_record(RID, record)
    repo.set_input_state(RID, MID, old_state)

    assert restart_handoff.advance(store.resident_record(RID)) is can_withdraw
    saved = store.resident_record(RID)['session_restart']['deferred']['handoff']
    assert scheduler.snapshot(request.execution_id)['status'] == 'queued'
    assert repo.input_state(RID, MID)['state'] == old_state
    if can_withdraw:
        assert saved['execution_id'] == next_request.execution_id
        assert saved['phase'] == 'withdrawn'
    else:
        assert saved == old_handoff
        assert scheduler.snapshot(next_request.execution_id)['status'] == 'queued'


def test_receipt_save_failure_keeps_exact_intent_for_recovery(resident, monkeypatch):
    store, repo, operations, original, native = resident
    save = resident_record_domain.save_resident_record
    def fail_receipt(value, **kw):
        if value.get('session_restart', {}).get('deferred', {}).get('handoff', {}).get('phase') == 'withdrawn':
            raise RuntimeError('receipt persistence failed')
        return save(value, **kw)
    monkeypatch.setattr(resident_record_domain, 'save_resident_record', fail_receipt)
    with pytest.raises(RuntimeError, match='receipt persistence failed'):
        resident_deferred_restart.advance(store.resident_record(RID))
    intent = copy.deepcopy(store.resident_record(RID)['session_restart']['deferred']['handoff'])
    assert not intent.get('phase')
    assert repo.input_state(RID, MID)['state'] == 'queued'
    monkeypatch.setattr(resident_record_domain, 'save_resident_record', save)
    assert resident_deferred_restart.advance(store.resident_record(RID)) is False
    current = store.resident_record(RID)
    assert current['session_restart']['status'] == 'completed'
    assert resident_execution_work.read(current)['execution_id'] == intent['replacement_execution_id']
    assert current['session_restart']['restart_id'] == original['restart_id']
    assert repo.input_state(RID, MID)['state'] == 'queued'
    assert not operations


@pytest.mark.parametrize('manual_close', [False, True])
def test_cancel_after_withdraw_restores_source_and_only_own_intake_transition(resident, manual_close):
    from management_portal.society_service.resident import restart_handoff as resident_restart_handoff
    store, repo, operations, original, native = resident
    assert resident_restart_handoff.advance(store.resident_record(RID)) is True
    record = store.resident_record(RID)
    if manual_close:
        resident_input_queue_domain.commit_resident_intake_state(record, 'closed')
    resident_deferred_restart.cancel(store.resident_record(RID), original['restart_id'])
    record = store.resident_record(RID)
    job = resident_execution_work.read(record)
    assert record['intake_open'] is (not manual_close)
    assert record['backend'] == 'claude'
    assert job['user_message_id'] == MID and not job.get('submitted_at')
    assert repo.input_state(RID, MID)['state'] == 'queued'
    assert not operations


def test_internal_handoff_terminal_does_not_project_user_cancellation(execution, monkeypatch):
    from management_portal.society_service.resident import restart_handoff as resident_restart_handoff
    scheduler, service, request, args = execution
    service.withdraw_unstarted(request.execution_id, **args)
    snapshot = scheduler.snapshot(request.execution_id)
    monkeypatch.setattr(resident_execution_engine_domain, 'resident_record_for_execution',
                        lambda *a: pytest.fail('handoff must not project a user terminal'))
    resident_execution_engine_domain._project_resident_execution_snapshot(RID, request.execution_id, snapshot)
    monkeypatch.setattr(resident_execution_engine_domain, '_resident_execution_event_cursor', lambda *a: 0)
    with pytest.raises(resident_restart_handoff.ExecutionHandedOff):
        resident_execution_engine_domain.wait_for_resident_execution(
            SimpleNamespace(wait=lambda *a, **kw: snapshot), execution_id=request.execution_id,
            actor='alice', resident_id=RID, user_message_id=MID,
        )


def test_deferred_restart_reattaches_waiter_after_worker_claim(resident, execution, monkeypatch):
    store, _, _, _, _ = resident
    scheduler, _, request, _ = execution
    with scheduler.changes.connect() as connection:
        connection.execute("UPDATE executions SET attempts=1 WHERE execution_id=%s", (request.execution_id,))
        connection.commit()
    resumed = []
    monkeypatch.setattr(resident_deferred_restart.resident_domain_port, "resume_resident_execution", resumed.append)
    assert resident_deferred_restart.advance(store.resident_record(RID)) is False
    assert resumed == [RID]
    assert resident_execution_work.read(store.resident_record(RID))["execution_id"] == request.execution_id
