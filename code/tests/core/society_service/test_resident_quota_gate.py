"""Quota projection uses the real scheduler and isolated Resident storage.

:design: decision_d40f59f5508f, decision_c524c775e0be

:module: resident.identity
"""
from pathlib import Path
import subprocess
from types import SimpleNamespace
import time

import pytest
from tests.support.resident_quota_policy import put_quota_policy

from management_portal.execution.service import ExecutionService, ExecutionServiceServer
from management_portal.execution.accounts import registrations as account_registrations
from management_portal.society_service.resident import catalog as resident_catalog, input_queue_domain as resident_input_queue_domain, protocol as resident_protocol
from management_portal.society_service.domain_ports import execution_port
from tests.support.conversation_account_resolution_batch_test_support import catalog, populate, ACTOR
from tests.support.codex_quota_reserve_test_support import scheduler, sample, submit, claim
from tests.support.agent_data_test_support import register_session
from tests.support.execution_test_support import patch_scheduler_time


def test_idle_quota_gate_preserves_manual_intake_and_original_queue(catalog, scheduler, monkeypatch):
    ids = populate(2, routes=[('codex', 'one'), ('codex', 'two')])
    service = SimpleNamespace(binding_quota_states=lambda bindings: scheduler.binding_quota_states(bindings))
    monkeypatch.setattr(execution_port, 'service', lambda: service)
    scheduler.configure_capacity('codex:one', 8, 0, 0, actor=ACTOR, close_threshold={'value': 0, 'unit': '%'})
    scheduler.update_account_quota('codex_one', sample(100))
    scheduler.update_account_quota('codex_two', sample(10))
    before = resident_catalog.get_catalog().get(ids[0])
    items = resident_protocol.get_resident_states(ids, ACTOR)['items']
    assert items[0]['state']['execution_gate']['reason'] == ''
    assert items[0]['state']['execution_gate']['state'] == 'open'
    assert items[0]['state']['intake_state'] == 'open'
    assert items[0]['state']['work_state'] == 'idle'
    assert items[0]['controls']['can_send'] is True
    assert items[0]['controls']['send_hint'] == ''
    assert items[1]['state']['execution_gate']['state'] == 'open'
    assert resident_catalog.get_catalog().get(ids[0]) == before
    original = submit(scheduler, binding_id='resident:' + ids[0])
    assert claim(scheduler)['execution']['execution_id'] == original.execution_id
    scheduler.update_account_quota('codex_one', {'status': 'unknown', 'observed_at': 0})
    with monkeypatch.context() as clock:
        patch_scheduler_time(clock, SimpleNamespace(time=lambda: time.time() + 61))
        assert resident_protocol.get_resident_states(ids[:1], ACTOR)['items'][0]['state']['execution_gate']['reason'] == ''
    scheduler.update_account_quota('codex_one', sample(10))
    assert resident_protocol.get_resident_states(ids[:1], ACTOR)['items'][0]['state']['execution_gate']['state'] == 'open'
    assert not scheduler.snapshot(original.execution_id)['scheduler']['cancel_requested']


def test_manual_close_override_and_missing_owner_are_distinct(catalog, scheduler, monkeypatch, put_quota_policy):
    ids = populate(2, routes=[('codex', 'one')])
    store = resident_catalog.get_catalog().state_store
    record = store.resident_record(ids[0]); record['intake_open'] = False
    store.put_resident_record(ids[0], record, commit_intake=True)
    scheduler.update_account_quota('codex_one', sample(100))
    binding = 'resident:' + ids[1]
    put_quota_policy({'binding_id': binding, 'revision': 1, 'enabled': True})
    monkeypatch.setattr(execution_port, 'service', lambda: SimpleNamespace(binding_quota_states=scheduler.binding_quota_states))
    items = resident_protocol.get_resident_states(ids, ACTOR)['items']
    assert items[0]['state']['execution_gate']['reason'] == 'manual'
    assert items[1]['state']['execution_gate']['state'] == 'open'
    def unavailable(_bindings):
        raise RuntimeError('isolated unavailable execution service')
    monkeypatch.setattr(execution_port, 'service', lambda: SimpleNamespace(binding_quota_states=unavailable))
    items = resident_protocol.get_resident_states(ids, ACTOR)['items']
    assert items[0]['state']['execution_gate']['reason'] == 'manual'
    assert items[1]['state']['execution_gate']['state'] == 'open'
    assert items[1]['controls']['can_send'] is True
    assert items[1]['controls']['send_hint'] == ''


@pytest.mark.parametrize('bound', [False, True])
def test_waiting_restart_keeps_current_account_on_closed_gate(catalog, monkeypatch, bound):
    """Closing intake for a pending switch must not hide the source account."""
    from management_portal.society_service.resident import execution_gate as resident_execution_gate

    rid = populate(1, routes=[('codex', 'one')])[0]
    store = resident_catalog.get_catalog().state_store
    record = store.resident_record(rid)
    if bound:
        register_session(record, 'waiting-restart-source', backend_route_id='two')
    record['intake_open'] = False
    record['session_restart'] = {
        'status': 'accepted', 'phase': 'waiting_current_execution',
        'target': {'provider': 'codex', 'account_id': 'codex_one'},
    }
    store.put_resident_record(rid, record, commit_intake=True)
    before = store.resident_record(rid)

    def forbidden():
        raise AssertionError('closed intake needs no Scheduler quota RPC')

    monkeypatch.setattr(execution_port, 'service', forbidden)
    snapshot = {'state': {'intake_state': 'closed', 'work_state': 'running'}}
    projected = resident_execution_gate.project_states(
        {rid: snapshot}, resident_records={rid: before})[rid]
    assert projected['state']['execution_gate'] == {
        'state': 'closed', 'reason': 'manual',
        'account_id': 'codex_two' if bound else 'codex_one',
    }
    assert snapshot == {'state': {'intake_state': 'closed', 'work_state': 'running'}}
    assert store.resident_record(rid) == before


def test_quota_gate_rpc_and_read_access_batch(catalog, scheduler, monkeypatch):
    ids = populate(5, hidden=(4,), routes=[('codex', 'one')])
    scheduler.configure_capacity('codex:one', 8, 0, 0, actor=ACTOR, close_threshold={'value': 2, 'unit': '%'})
    scheduler.update_account_quota('codex_one', sample(99))
    calls = []
    server = SimpleNamespace(scheduler=scheduler)
    def request(method, params, **kwargs):
        assert kwargs == {'timeout': 3.0, 'restart_wait': 0.0, 'retry_on_unavailable': False}
        calls.append((method, params))
        return ExecutionServiceServer.dispatch(server, method, params)
    service = ExecutionService(client=SimpleNamespace(request=request))
    monkeypatch.setattr(execution_port, 'service', lambda: service)
    result = resident_protocol.get_resident_states(ids, ACTOR)['items']
    assert len(result) == 4
    assert calls == []
    assert all(x['state']['execution_gate']['state'] == 'open' for x in result)
    calls.clear()
    assert resident_protocol.get_resident_states([], ACTOR)['items'] == []
    assert calls == []


def test_bound_route_and_only_acknowledged_override_control_projection(catalog, scheduler, monkeypatch):
    rid = populate(1, routes=[('codex', 'one')])[0]
    store = resident_catalog.get_catalog().state_store
    record = store.resident_record(rid)
    register_session(record, 'isolated-session-two', backend_route_id='two')
    scheduler.update_account_quota('codex_one', sample(10))
    scheduler.update_account_quota('codex_two', sample(100))
    policy = {'binding_id': 'resident:' + rid, 'enabled': True, 'revision': 1}
    record['quota_reserve_override'] = policy
    store.put_resident_record(rid, record, commit_configuration=True)
    monkeypatch.setattr(execution_port, 'service', lambda: SimpleNamespace(binding_quota_states=scheduler.binding_quota_states))
    snapshot = resident_protocol.get_resident_conversation_snapshot(rid, ACTOR)
    gate = snapshot['state']['execution_gate']
    assert (gate['account_id'], gate['state']) == ('codex_two', 'open')
    assert snapshot['controls']['can_send'] is True
    assert snapshot['controls']['send_hint'] == ''
    updated = resident_protocol.get_resident_state(rid, ACTOR)
    assert updated['state']['execution_gate']['state'] == 'open'
    assert updated['state']['intake_state'] == snapshot['state']['intake_state'] == 'open'
    assert updated['controls']['send_hint'] == ''


def test_disabled_and_missing_accounts_cannot_be_opened_by_quota_override(catalog, scheduler, put_quota_policy):
    binding = 'resident:resident_000000000001'
    scheduler.update_account_quota('codex_one', sample(10))
    put_quota_policy({'binding_id': binding, 'enabled': True, 'revision': 1})
    account_registrations.update_registration('codex_one', {'enabled': False}, 1, ACTOR)
    assert scheduler.binding_quota_states({binding: 'codex_one'})[binding]['reason'] == 'account_disabled'
    missing = scheduler.binding_quota_states({binding: 'missing'})[binding]
    assert (missing['state'], missing['reason']) == ('unknown', 'account_unavailable')


def test_expired_account_keeps_the_original_request_queued_until_login(catalog, scheduler):
    from management_portal.execution.accounts.login_store import login_store

    rid, = populate(1, routes=[('codex', 'one')])
    login_store().observe('codex_one', 'login_expired')
    request = submit(scheduler, binding_id='resident:' + rid)
    assert not claim(scheduler)['claimed']
    item, = resident_protocol.get_resident_states([rid], ACTOR)['items']
    assert item['state']['intake_state'] == 'open'
    assert item['controls']['can_send']
    assert item['controls']['quota_switch']['reason'] == 'login_expired'
    login_store().observe('codex_one', 'logged_in')
    assert claim(scheduler)['execution']['execution_id'] == request.execution_id


def test_invalid_or_empty_gate_requests_do_not_read_accounts_or_database(scheduler, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('invalid requests must not read accounts or database')
    monkeypatch.setattr(scheduler.accounts, 'accounts', forbidden)
    monkeypatch.setattr(scheduler.changes, 'connect', forbidden)
    assert scheduler.binding_quota_states({}) == {}
    for invalid in ([], {'invalid binding': 'codex_one'}, {'resident:r': ''},
                    {f'resident:resident_{n:012x}': 'codex_one' for n in range(501)}):
        with pytest.raises(ValueError):
            scheduler.binding_quota_states(invalid)


def test_older_execution_service_is_unknown_not_open(catalog, monkeypatch):
    rid = populate(1, routes=[('codex', 'one')])[0]
    def old_service(_bindings):
        raise ValueError('unsupported ExecutionService method: scheduler.quota_states')
    monkeypatch.setattr(execution_port, 'service', lambda: SimpleNamespace(binding_quota_states=old_service))
    state = resident_protocol.get_resident_state(rid, ACTOR)['state']
    assert state['intake_state'] == 'open'
    assert state['execution_gate']['state'] == 'open'


def test_disappearing_identity_never_uses_a_default_account(monkeypatch):
    from management_portal.society_service.resident import execution_gate as resident_execution_gate, backend as resident_backend
    def forbidden(*args, **kwargs):
        raise AssertionError('no route or account reads for an absent identity')
    monkeypatch.setattr(resident_backend, 'session_routes_for_bindings', forbidden)
    rid = 'resident_000000000001'
    before = {rid: {'state': {'intake_state': 'open', 'work_state': 'idle'}}}
    result = resident_execution_gate.project_states(before, resident_records={})
    assert result[rid]['state']['execution_gate'] == {'state': 'unknown', 'reason': 'account_unavailable'}
    assert before == {rid: {'state': {'intake_state': 'open', 'work_state': 'idle'}}}


def test_family_facade_uses_live_role_health_not_its_retained_account(catalog, scheduler, monkeypatch):
    """门面不执行模型；角色耗尽与缺失告警联系人仍须真实显示。

    :design: decision_44cf587c1721
    """
    from management_portal.society_service.family import facade as family_facade
    from tests.support.family_test_support import set_role

    facade, router, steward = populate(3, routes=[('codex', 'one'), ('codex', 'two'), ('codex', 'two')])
    for rid, role in ((facade, 'facade'), (router, 'router'), (steward, 'steward')):
        set_role(rid, family_id='fbi_quota_gate', role=role, actor=ACTOR)
    queried = []
    def quota_states(bindings):
        queried.append(dict(bindings))
        return scheduler.binding_quota_states(bindings)
    monkeypatch.setattr(execution_port, 'service', lambda: SimpleNamespace(binding_quota_states=quota_states))
    for route in ('one', 'two'):
        scheduler.configure_capacity('codex:' + route, 8, 0, 0, actor=ACTOR,
                                     close_threshold={'value': 0, 'unit': '%'})
    scheduler.update_account_quota('codex_one', sample(100))
    scheduler.update_account_quota('codex_two', sample(20))
    record = resident_catalog.get_catalog().get(facade)
    projected = resident_protocol.get_resident_state(facade, ACTOR)
    assert projected['state']['execution_gate'] == {'state': 'open', 'reason': ''}
    assert projected['controls']['send_hint'] == ''
    assert queried == []  # No account lookup or admission override for the facade.
    presentation = resident_protocol.get_resident_conversation_snapshot(facade, ACTOR)['family_facade']
    roles = [n for n in presentation['nodes'] if n['role'] in ('router', 'steward')]
    assert {n['availability']['status'] for n in roles} == {'available'}
    assert presentation['alert_contact']['status'] == 'missing'
    assert queried == []

    # No migration ledger exists yet. The live gate still exposes the failure.
    scheduler.update_account_quota('codex_two', sample(100))
    roles = [n for n in resident_protocol.get_resident_conversation_snapshot(facade, ACTOR)['family_facade']['nodes']
             if n['role'] in ('router', 'steward')]
    assert {n['availability']['status'] for n in roles} == {'available'}
    assert family_facade.chat_presentation(record)['alert_contact']['status'] == 'missing'
    assert resident_protocol.get_resident_state(facade, ACTOR)['state']['execution_gate']['state'] == 'open'

    # A physical-account problem never undoes the user's explicit intake switch.
    resident_input_queue_domain.commit_resident_intake_state(record, 'closed')
    assert resident_protocol.get_resident_state(facade, ACTOR)['state']['execution_gate'] == {
        'state': 'closed', 'reason': 'manual'}


def test_family_role_unknown_quota_is_not_projected_as_healthy(catalog, monkeypatch):
    from management_portal.society_service.family import facade as family_facade
    from tests.support.family_test_support import set_role
    facade, router = populate(2, routes=[('codex', 'one')])
    set_role(facade, family_id='fbi_missing_role', actor=ACTOR)
    set_role(router, family_id='fbi_missing_role', role='router', actor=ACTOR)
    def unavailable(_bindings):
        raise OSError('execution service unavailable')
    monkeypatch.setattr(execution_port, 'service', lambda: SimpleNamespace(binding_quota_states=unavailable))
    roles = {n['role']: n for n in family_facade.chat_presentation(resident_catalog.get_catalog().get(facade))['nodes']}
    assert roles['router']['availability']['status'] == 'available'
    assert roles['steward']['availability']['status'] == 'unavailable'
    assert '角色不存在' in roles['steward']['availability']['reason']


def test_browser_protocol_keeps_the_latest_quota_gate_across_events_and_receipts():
    """前端 Resident 协议保留最新的额度闸门，事件和控制回执不会把它误判为开放

    resident_protocol.js 中缺少闸门的状态显示为未知；手动关闭优先于额度覆盖，额度用尽、预留与恢复未确认显示 CLOSED。
    不带闸门的状态事件和精简的控制回执保留已知闸门与发送提示；同一游标下批量刷新的新额度结果可以到达对话且不回退工作状态；
    批量刷新失败可重试且不清除已知保护；只订阅 Chat 的页面也参与批量刷新。

    :module: resident.conversation
    """
    script = Path(__file__).resolve().parents[1] / "javascript/resident_execution_gate.cjs"
    result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("transition, expected", [("quota:first", "quota_threshold"), ("operator", "manual")])
def test_current_close_reason_is_scoped_to_its_transition(catalog, transition, expected):
    from management_portal.society_service.resident import execution_gate as gate
    rid, = populate(1, routes=[('codex', 'one')])
    store = resident_catalog.get_catalog().state_store
    record = store.resident_record(rid)
    record.update(intake_open=False, intake_transition_id=transition)
    store.put_resident_record(rid, record, commit_intake=True)
    item = resident_protocol.get_resident_states([rid], ACTOR)['items'][0]
    assert item['state']['execution_gate']['reason'] == expected
    assert item['controls']['send_hint'] == gate.HINTS[expected]
    history = [
        {'intake_state': 'closed', 'intake_transition_id': 'operator'},
        {'intake_state': 'open'},
        {'intake_state': 'closed'},
        {'intake_state': 'closed', 'execution_gate': {'state': 'closed', 'reason': 'quota_threshold'}},
    ]
    events = gate.project_state_sequence(rid, history, resident_record=record)
    assert [event['execution_gate']['reason'] for event in events] == ['manual', '', '', 'quota_threshold']
