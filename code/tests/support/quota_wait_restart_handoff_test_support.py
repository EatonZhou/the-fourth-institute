"""Shared test fixtures for quota wait restart handoff."""

from __future__ import annotations
from management_portal.society_service.resident import prompt_domain as resident_prompt_domain
import time
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import pytest
from management_portal.execution.providers.codex import runtime_settings as codex_runtime_settings
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.execution.contracts import ExecutionRequest, SessionOptions, SystemInstructions
from management_portal.execution.providers.catalog import AgentProvider
from management_portal.society_service.resident import catalog as resident_catalog, conversation_stream as resident_conversation_stream, deferred_restart as resident_deferred_restart, execution_work as resident_execution_work, record_domain as resident_record_domain, restart_domain as resident_restart_domain
from management_portal.society_service import execution_client
from management_portal.society_service.domain_ports import execution_port
from management_portal.society_service.state_store import LineageDataStore
from tests.support.execution_layer_test_support import _stack, _close
from tests.support.lineage_catalog_test_support import _lineage_definition, _record
from tests.support.session_restart_test_support import _restart_domain


RID = "resident_aaaaaaaaaaaa"


MID = "msg_original"


@pytest.fixture
def execution(tmp_path):
    scheduler, server, thread, client, service = _stack(tmp_path)
    request = ExecutionRequest.new(
        actor="alice", agent_id=RID, prompt="old provider preparation",
        service_type="agent_session", provider="claude", operation="turn",
        session=SessionOptions(mode="persistent", binding_id="resident:" + RID),
    )
    scheduler.submit(request)
    args = dict(actor="alice", binding_id="resident:" + RID,
                operation_id="restart_original", replacement_execution_id="execution-replacement",
                performed_by="steward")
    try:
        yield scheduler, service, request, args
    finally:
        _close(server, thread)


def exercise_withdrawal_replay(execution):
    scheduler, service, request, args = execution
    receipt = service.withdraw_unstarted(request.execution_id, **args)
    assert receipt['withdrawn'] is True
    snapshot = scheduler.snapshot(request.execution_id)
    assert snapshot['status'] == 'cancelled'
    assert snapshot['result']['unstarted_handoff']['operation_id'] == args['operation_id']
    service.acknowledge(request.execution_id, actor='alice')
    scheduler.prune_terminal(older_than_epoch=time.time() + 1)
    assert service.withdraw_unstarted(request.execution_id, **args) == receipt
    with pytest.raises(PermissionError):
        scheduler.withdraw_unstarted(request.execution_id, **{**args, 'actor': 'intruder'})
    with pytest.raises(ValueError, match='another operation'):
        scheduler.withdraw_unstarted(request.execution_id, **{**args, 'operation_id': 'another'})


def exercise_withdrawal_claim_race(execution):
    scheduler, service, request, args = execution
    scheduler.register_worker(worker_id='test-worker', build_id='test', capabilities=['agent_session:claude'])
    barrier = threading.Barrier(2)
    def withdraw():
        barrier.wait()
        return service.withdraw_unstarted(request.execution_id, **args)
    def claim():
        barrier.wait()
        return scheduler.claim(worker_id='test-worker', capabilities=['agent_session:claude'])
    with ThreadPoolExecutor(max_workers=2) as pool:
        withdrawal, claimed = pool.submit(withdraw), pool.submit(claim)
        withdrawal, claimed = withdrawal.result(), claimed.result()
    assert withdrawal['withdrawn'] != claimed['claimed'], (withdrawal, claimed)
    assert scheduler.snapshot(request.execution_id)['status'] == ('cancelled' if withdrawal['withdrawn'] else 'claimed')


@pytest.fixture
def resident(monkeypatch, execution, request):
    mode = getattr(request, 'param', 'quota_switch')
    automatic = mode in {'auto_recover_account', 'retire_account'}
    portal_reason = '' if automatic else mode
    scheduler, service, request, args = execution
    store = LineageDataStore()
    transaction = store.transaction
    real_read, real_active = resident_execution_work.read, resident_execution_work.is_active
    _, operations, _ = _restart_domain(monkeypatch, source_provider='claude', source_route='deepseek_primary')
    # The explicit target model is checked against the Codex account's model
    # catalog; use the same fixture catalog as the settings reconciliation.
    real_catalog = AgentProvider.catalog
    monkeypatch.setattr(AgentProvider, 'catalog', lambda self, route='': (
        codex_runtime_settings.codex_runtime_catalog(account_id=route) if self.provider == 'codex'
        else real_catalog(self, route)))
    monkeypatch.setattr(resident_prompt_domain, 'resident_system_instructions',
                        lambda *a, **kw: SystemInstructions())
    # The existing fixture replaces only native/provider work here. Restore the
    # actual durable Job, restart and Mailbox repositories for the whole handoff.
    monkeypatch.setattr(store, 'transaction', transaction)
    monkeypatch.setattr(resident_catalog, 'get_catalog', lambda: SimpleNamespace(state_store=store))
    monkeypatch.setattr(resident_execution_work, 'read', real_read)
    monkeypatch.setattr(resident_execution_work, 'is_active', real_active)
    monkeypatch.setattr(resident_execution_work, '_post_execution_commit', lambda *a, **k: None)
    lineage = _lineage_definition()
    store.put_lineage_definition(lineage['lineage_id'], lineage, {})
    record = _record(RID)
    record.update(backend='claude', backend_route_id='deepseek_primary', intake_open=True)
    store.put_resident_record(RID, record, commit_configuration=True)
    monkeypatch.setattr(resident_record_domain, 'find_resident', store.resident_record)
    monkeypatch.setattr(resident_record_domain, 'find_resident_canonical', store.resident_record)
    monkeypatch.setattr(resident_record_domain, 'save_resident_record',
                        lambda value, **kw: store.put_resident_record(RID, value, **kw))
    monkeypatch.setattr(resident_record_domain, 'resolve_resident_runtime_target',
                        lambda *a, **kw: SimpleNamespace(record=store.resident_record(RID), resident_id=RID))
    native = execution_port.service()
    # Native preparation is the only simulated execution; withdrawal and its
    # receipt travel through the real ExecutionService socket and Scheduler.
    native.withdraw_unstarted = lambda *a, **kw: service.withdraw_unstarted(*a, **kw)
    monkeypatch.setattr(execution_port, 'service', lambda: native)
    monkeypatch.setattr(execution_client, 'service', lambda: service)
    repo = resident_conversation_stream.get_repository()
    message = dict(message_id=MID, role='user', author_id='alice',
                   content_parts=[{'type': 'text', 'text': 'original input'}])
    repo.accept_user_message(RID, message)
    repo.set_input_state(RID, MID, 'queued')
    queue = []
    for mid in ('msg_handoff_one', 'msg_handoff_two'):
        item = {**message, 'message_id': mid}
        repo.accept_user_message(RID, item)
        repo.set_input_state(RID, mid, 'queued')
        queue.append({'user_message_id': mid, 'input_message': item, 'actor': 'alice',
                      'effective_message': 'queued handoff', 'activation_policy': 'enqueue_and_trigger'})
    job = dict(execution_id=request.execution_id, user_message_id=MID, actor='alice',
               input_message=message, effective_message='original input', raw_message='original input',
               actual_sent_prompt='old provider preparation', runtime_context={'old': 'context'},
               submitted_at='2026-10-19T00:00:00Z', started_at='2026-10-19T00:00:00Z',
               activation_policy='enqueue_and_trigger', queue=queue)
    store.put_resident_execution_record(RID, job)
    # A cross-Provider migration names its target model; RestartSession admits
    # no other request, so the deferred payload carries it (decision_ccbb1cac24aa).
    payload = {'target_provider': 'codex', 'target_account': 'one', 'model': 'gpt-6-astra',
               'context_strategy': 'preserve', 'active_execution_policy': 'wait',
               'idempotency_key': 'original-migration'}
    if automatic:
        from management_portal.society_service.family import low_quota

        source = {'provider': 'claude', 'backend_route_id': 'deepseek_primary', 'account_id': 'claude_test', 'enabled': mode == 'retire_account'}
        native.accounts = lambda: {'accounts': [source]}
        monkeypatch.setattr(low_quota, 'preferred_account', lambda *a, **kw: {
            'provider': 'codex', 'backend_route_id': 'one', 'migration_model': 'gpt-6-astra',
        })
        payload = {'operation': 'switch_account', 'auto_recover_account': True,
                   'idempotency_key': 'original-migration'}
        if mode == 'retire_account':
            with pytest.raises(ValueError, match='使用的账号已更改'):
                resident_restart_domain.restart_resident_session(RID, 'alice', {**payload, 'retiring_account_id': 'other'})
            payload['retiring_account_id'] = 'claude_test'
    from management_portal.execution.accounts import backends
    backends.reconcile()
    receipt = resident_restart_domain.restart_resident_session(RID, 'alice', payload, portal_reason=portal_reason)
    if automatic:
        assert resident_restart_domain.restart_resident_session(RID, 'alice', payload) == receipt
    assert receipt['phase'] == 'waiting_current_execution'
    assert receipt.get('reason', '') == portal_reason
    return store, repo, operations, receipt, native


def exercise_deferred_request(resident, execution):
    store, repo, operations, original, native = resident
    scheduler, _, request, _ = execution
    # Migration completes synchronously after an unstarted withdrawal. It never
    # creates a preparation turn; the preserved business input runs later.
    assert resident_deferred_restart.advance(store.resident_record(RID)) is False
    current = store.resident_record(RID)
    job = resident_execution_work.read(current)
    assert current['session_restart']['status'] == 'completed', current['session_restart'].get('error', current['session_restart']['status'])
    assert current['session_restart']['configuration_only']
    assert current['session_restart']['context_result'] == 'pending_first_input'
    assert not operations
    assert current['session_restart']['restart_id'] == original['restart_id']
    assert current['session_restart']['request_id'] == original['request_id']
    assert current['intake_open'] is True
    assert not current['session_restart'].get('deferred')
    assert job['user_message_id'] == MID
    assert [item['user_message_id'] for item in job['queue']] == ['msg_handoff_one', 'msg_handoff_two']
    assert job['execution_id'] != request.execution_id
    assert not job.get('submitted_at')
    assert not job.get('runtime_context')
    assert job['effective_message'] == 'original input'
    assert 'old provider preparation' not in str(job)
    assert repo.input_state(RID, MID)['state'] == 'queued'
    expected_provider = 'codex'
    with AgentDataStore().database.read() as connection:
        records = {r['execution_id']: dict(r) for r in connection.execute(
            'SELECT execution_id,provider,status FROM executions WHERE execution_id=ANY(%s)',
            ([request.execution_id, job['execution_id']],),
        ).fetchall()}
    assert records[request.execution_id]['provider'] == 'claude'
    assert records[request.execution_id]['status'] == 'cancelled'
    assert records[job['execution_id']]['provider'] == expected_provider
    assert records[job['execution_id']]['status'] == 'preparing'
