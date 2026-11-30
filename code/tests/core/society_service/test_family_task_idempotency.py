"""Family maintenance messages use immutable, prepared input admission.

:module: lineage.team
:design: decision_44cf587c1721
"""

from tests.support.family_tasks_test_support import configured_family  # noqa: F401 - fixture dependencies
from tests.support.family_task_idempotency_test_support import _snapshot, _summary_input, real_family
import copy
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier

import pytest

from management_portal.society_service.resident import conversation_stream as resident_conversation_stream, execution_work as resident_execution_work, intake_domain as resident_intake_domain, prepared_inputs as resident_prepared_inputs
from management_portal.society_service.resident.intake_domain import deliver_resident_message_content
from management_portal.society_service.resident.record_domain import find_resident
from tests.support.isa_test_support import ACTOR, ok, run
from tests.support.family_tasks_test_support import charters, future_creation_store, lineage, _task_duty, _edit_task








def _accepted(family, arguments):
    ok('PrepareResidentInput', arguments, actor=family['facade'])
    return ok('DeliverMessage', arguments, actor=family['facade'])


@pytest.mark.parametrize('terminal', [None, 'completed', 'cancelled', 'failed'])
def test_summary_replay_by_different_actor_keeps_first_envelope(real_family, terminal):
    """Changed issuers are rejected; the original issuer can replay every retained terminal."""
    _, block = real_family
    f = block['family']; mid = 'msg_10000000000000000000000000000001'
    args = _summary_input(f, mid)
    first = _accepted(f, args)
    repo = resident_conversation_stream.get_repository()
    assert repo.input_state(f['steward'], mid)['state'] == 'queued'
    if terminal:
        repo.commit_user_message(f['steward'], repo.stored_message(f['steward'], mid))
        repo.set_input_state(f['steward'], mid, terminal)
        resident_execution_work.clear(find_resident(f['steward']))
    before = _snapshot(f, mid)
    refused = run('DeliverMessage', args, actor=ACTOR)
    assert refused.status == 'failed' and refused.error['commit_state'] == 'not_committed'
    assert _snapshot(f, mid) == before
    repeated = ok('DeliverMessage', args, actor=f['facade'])
    assert repeated['message_id'] == first['message_id'] == mid
    assert _snapshot(f, mid) == before
    assert before['message']['author_id'] == f['facade']
    assert before['message']['origin']['initiated_by']['id'] == f['facade']
    assert len(before['accepted']) + sum(m['message_id'] == mid for m in before['messages']) == 1


@pytest.mark.parametrize('changed', [
    {'trigger': 'review'}, {'facts': {'purpose': 'changed'}},
    {'source_message_id': 'msg_20000000000000000000000000000099'},
    {'event': {'id': 'event_changed', 'type': 'timer.tick'}},
])
def test_same_message_id_rejects_different_family_request(real_family, changed):
    _, block = real_family; f = block['family']
    mid = 'msg_20000000000000000000000000000001'
    facts = {'trigger': 'summary', 'facts': {'purpose': 'summary'},
             'source_message_id': 'msg_20000000000000000000000000000002',
             'event': {'id': 'event_original', 'type': 'timer.tick'}}
    args = _summary_input(f, mid, facts)
    _accepted(f, args); before = _snapshot(f, mid)
    refused = run('DeliverMessage', _summary_input(f, mid, {**facts, **changed}), actor=f['facade'])
    assert refused.status == 'failed' and refused.error['commit_state'] == 'not_committed'
    assert _snapshot(f, mid) == before


def test_concurrent_callers_accept_one_family_input(real_family):
    _, block = real_family; f = block['family']; mid = 'msg_30000000000000000000000000000001'
    args = _summary_input(f, mid)
    ok('PrepareResidentInput', args, actor=f['facade'])
    barrier = Barrier(2)
    def deliver():
        barrier.wait(timeout=10)
        return ok('DeliverMessage', args, actor=f['facade'])
    with ThreadPoolExecutor(max_workers=2) as pool:
        calls = [pool.submit(deliver) for _ in range(2)]
        receipts = [call.result(timeout=30) for call in calls]
    assert [r['message_id'] for r in receipts] == [mid, mid]
    snap = _snapshot(f, mid)
    assert snap['state']['state'] == 'queued' and len(snap['accepted']) == 1
    assert snap['work']['user_message_id'] == mid and not snap['work'].get('queue')


def test_changed_trigger_to_router_cannot_reuse_steward_task_identity(real_family):
    _, block = real_family; f = block['family']; mid = 'msg_31000000000000000000000000000001'
    args = _summary_input(f, mid)
    _accepted(f, args); before = _snapshot(f, mid)
    router_before = copy.deepcopy(resident_execution_work.read(find_resident(f['router'])))
    refused = run('DeliverMessage', {**args, 'resident_id': f['router']}, actor=f['facade'])
    assert refused.status == 'failed' and refused.error['commit_state'] == 'not_committed'
    assert _snapshot(f, mid) == before
    assert resident_conversation_stream.get_repository().message(f['router'], mid) is None
    assert resident_execution_work.read(find_resident(f['router'])) == router_before


def test_new_identity_accepts_new_input_and_old_replay_keeps_queue(real_family):
    _, block = real_family; f = block['family']
    first = _summary_input(f, 'msg_40000000000000000000000000000001')
    second = _summary_input(f, 'msg_40000000000000000000000000000002')
    _accepted(f, first); _accepted(f, second)
    mid = first['message']['message_id']; other = second['message']['message_id']
    before = _snapshot(f, mid)
    state = resident_conversation_stream.get_repository().input_state(f['steward'], other)
    assert state['state'] == 'queued'
    assert [item['user_message_id'] for item in before['work']['queue']] == [other]
    ok('DeliverMessage', first, actor=f['facade'])
    assert _snapshot(f, mid) == before
    assert resident_conversation_stream.get_repository().input_state(f['steward'], other) == state


def test_template_edit_does_not_rewrite_accepted_task_but_new_input_uses_edit(real_family):
    body, block = real_family; f = block['family']; mid = 'msg_50000000000000000000000000000001'
    args = _summary_input(f, mid); _accepted(f, args); before = _snapshot(f, mid)
    _edit_task(body, _task_duty(body, block, 'summary'),
               task_prompt='Updated summary contract ${facts} ${guide_path} ${guide_version}').raise_for_error()
    ok('DeliverMessage', args, actor=f['facade'])
    assert _snapshot(f, mid) == before
    new = _summary_input(f, 'msg_50000000000000000000000000000002'); _accepted(f, new)
    message = resident_conversation_stream.get_repository().message(f['steward'], new['message']['message_id'])
    assert message['content_parts'][0]['text'].startswith('Updated summary contract ')


def test_equivalent_fact_key_order_replays_without_new_admission(real_family):
    """Canonical envelope field order is irrelevant; rendered task text stays frozen."""
    _, block = real_family; f = block['family']; mid = 'msg_60000000000000000000000000000001'
    args = _summary_input(f, mid, {'count': 2, 'members': ['A', 'B']}); _accepted(f, args)
    before = _snapshot(f, mid)
    # Reorder JSON object fields, never silently regenerate a different text.
    message = dict(reversed(list(args['message'].items())))
    replay = {**dict(reversed(list(args.items()))), 'message': message}
    ok('DeliverMessage', replay, actor=f['facade'])
    assert _snapshot(f, mid) == before
    # The old owner canonicalized facts before rendering. Current admission
    # owns exact text: re-rendering reversed facts must not rewrite that text.
    reordered = _summary_input(f, mid, {'members': ['A', 'B'], 'count': 2})
    assert reordered['message']['content_parts'] != args['message']['content_parts']
    refused = run('DeliverMessage', reordered, actor=f['facade'])
    assert refused.status == 'failed' and refused.error['commit_state'] == 'not_committed'
    assert _snapshot(f, mid) == before


@pytest.mark.parametrize('edit_template', [False, True])
def test_legacy_input_without_dispatch_snapshot_keeps_original_or_rejects_ambiguity(real_family, edit_template):
    body, block = real_family; f = block['family']; mid = 'msg_70000000000000000000000000000001'
    args = _summary_input(f, mid)
    # Ordinary historical admission has no prepared intent. It remains owned
    # by intake and must never be retroactively reserved by another protocol.
    ok('DeliverMessage', args, actor=f['facade'])
    repo = resident_conversation_stream.get_repository()
    repo.commit_user_message(f['steward'], repo.stored_message(f['steward'], mid))
    repo.set_input_state(f['steward'], mid, 'completed')
    resident_execution_work.clear(find_resident(f['steward']))
    before = _snapshot(f, mid)
    if edit_template:
        _edit_task(body, _task_duty(body, block, 'summary'), task_prompt='Changed legacy ${facts}').raise_for_error()
    refused = run('PrepareResidentInput', args, actor=f['facade'])
    assert refused.status == 'failed' and refused.error['commit_state'] == 'not_committed'
    replay = run('DeliverMessage', _summary_input(f, mid) if edit_template else args, actor=f['facade'])
    assert replay.status == ('failed' if edit_template else 'committed')
    ok('DeliverMessage', args, actor=f['facade'])
    assert _snapshot(f, mid) == before


def test_cancelled_waiting_task_without_trace_is_not_admitted_again(real_family):
    _, block = real_family; f = block['family']
    head = _summary_input(f, 'msg_80000000000000000000000000000001')
    args = _summary_input(f, 'msg_80000000000000000000000000000002')
    _accepted(f, head); _accepted(f, args); mid = args['message']['message_id']
    assert ok('CancelInput', {'resident_id': f['steward'], 'message_id': mid})['input_state']['state'] == 'cancelled'
    before = _snapshot(f, mid)
    assert before['message'] is None
    ok('DeliverMessage', args, actor=f['facade'])
    refused = run('DeliverMessage', _summary_input(f, mid, {'changed': True}), actor=f['facade'])
    assert refused.status == 'failed' and refused.error['commit_state'] == 'not_committed'
    assert _snapshot(f, mid) == before
    assert before['work']['user_message_id'] == head['message']['message_id'] and not before['work'].get('queue')


def test_fact_number_changed_to_boolean_is_a_different_request(real_family):
    _, block = real_family; f = block['family']; mid = 'msg_90000000000000000000000000000001'
    args = _summary_input(f, mid, {'count': 1}); _accepted(f, args); before = _snapshot(f, mid)
    refused = run('DeliverMessage', _summary_input(f, mid, {'count': True}), actor=f['facade'])
    assert refused.status == 'failed' and refused.error['commit_state'] == 'not_committed'
    assert _snapshot(f, mid) == before


@pytest.mark.parametrize('fault', ['before_intent_commit', 'after_intent_commit', 'after_admission'])
def test_interrupted_dispatch_resumes_first_committed_intent_once(real_family, monkeypatch, fault):
    body, block = real_family; f = block['family']; mid = 'msg_a0000000000000000000000000000001'
    args = _summary_input(f, mid); repo = resident_conversation_stream.get_repository()
    database = repo.state_store.database
    def interrupt_delivery(*a, **kw):
        if fault == 'after_admission':
            deliver_resident_message_content(*a, **kw)
        raise RuntimeError('Injected interruption: ' + fault)
    with monkeypatch.context() as patch:
        if fault == 'before_intent_commit':
            transaction = database.transaction
            @contextmanager
            def abort_intent(*a, **kw):
                with transaction(*a, **kw) as connection:
                    yield connection
                    if resident_prepared_inputs.read_row(connection, mid):
                        raise RuntimeError('Injected before intent commit')
            patch.setattr(database, 'transaction', abort_intent)
            interrupted = run('PrepareResidentInput', args, actor=f['facade'])
        else:
            ok('PrepareResidentInput', args, actor=f['facade'])
            patch.setattr(resident_intake_domain, 'deliver_resident_message_content', interrupt_delivery)
            interrupted = run('DeliverMessage', args, actor=f['facade'])
        assert interrupted.status == 'failed' and 'Injected' in interrupted.error['message']
    with database.read() as connection:
        assert (resident_prepared_inputs.read_row(connection, mid) is None) == (fault == 'before_intent_commit')
    assert (repo.message(f['steward'], mid) is not None) == (fault == 'after_admission')
    before = _snapshot(f, mid) if fault == 'after_admission' else None
    _edit_task(body, _task_duty(body, block, 'summary'), task_prompt='New after interruption ${facts}').raise_for_error()
    if fault == 'before_intent_commit':
        args = _summary_input(f, mid)
        ok('PrepareResidentInput', args, actor=f['facade'])
    result = ok('DeliverMessage', args, actor=f['facade'])
    after = _snapshot(f, mid)
    assert result['message_id'] == mid and after['state']['state'] == 'queued'
    assert len(after['accepted']) == 1
    assert after['work']['user_message_id'] == mid and not after['work'].get('queue')
    assert after['message']['content_parts'] == args['message']['content_parts']
    assert after['message']['content_parts'][0]['text'].startswith('New after interruption ') is (fault == 'before_intent_commit')
    if before is not None:
        assert after == before
