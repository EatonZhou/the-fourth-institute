"""Interrupted fixed task inputs recover from durable admission evidence.

:module: lineage.team
:design: decision_b77fde81e7a0
"""
from contextlib import contextmanager

import pytest

from management_portal.hatg import routing
from management_portal.hatg.contracts import InstructionCall, InstructionContext
from management_portal.society_service.resident import intake_domain as resident_intake_domain, prepared_inputs as resident_prepared_inputs
from management_portal.society_service.resident import conversation_stream as resident_conversation_stream
from tests.support.family_task_idempotency_test_support import real_family, _snapshot as _admitted_snapshot, _summary_input
from tests.support.isa_test_support import ok, run
from tests.support.family_tasks_test_support import charters, configured_family, future_creation_store, lineage  # noqa: F401


class Crash(BaseException):
    pass


def _snapshot(family, message_id):
    from copy import deepcopy
    from management_portal.society_service.resident import execution_work as resident_execution_work
    from management_portal.society_service.resident.record_domain import find_resident
    repo = resident_conversation_stream.get_repository()
    target = family['steward']
    try:
        repo.input_state(target, message_id)
    except KeyError:
        return deepcopy({'message': repo.message(target, message_id), 'state': None,
            'work': resident_execution_work.read(find_resident(target)),
            'messages': repo.read_messages(target),
            'accepted': repo.state_store.mailbox_entries([target], message_ids=[message_id])})
    return _admitted_snapshot(family, message_id)


@pytest.mark.parametrize('boundary', ['before_intent', 'after_intent', 'after_intake', 'after_receipt', 'cancelled'])
def test_interrupted_task_reconciles_frozen_intent_once(real_family, monkeypatch, boundary):
    """Only an admitted delivery can recover its committed receipt after interruption."""
    _, block = real_family; family = block['family']
    mid = 'msg_60000000000000000000000000000001'
    args = _summary_input(family, mid)
    preparing = boundary in {'before_intent', 'after_intent'}
    if not preparing:
        ok('PrepareResidentInput', args, actor=family['facade'])
    call = InstructionCall.from_payload({
        'instruction': 'PrepareResidentInput' if preparing else 'DeliverMessage',
        'idempotency_key': 'interrupted-summary', 'arguments': args})
    context = InstructionContext(family['facade'], 'web')
    kernel = routing.kernel_for('lineage', required=True)
    repo = resident_conversation_stream.get_repository()
    original = resident_intake_domain.deliver_resident_message_content
    def interrupt(*a, **kw):
        original(*a, **kw)
        raise Crash()
    with monkeypatch.context() as patch:
        if boundary == 'before_intent':
            database = repo.state_store.database
            transaction = database.transaction
            @contextmanager
            def abort(*a, **kw):
                with transaction(*a, **kw) as connection:
                    yield connection
                    if resident_prepared_inputs.read_row(connection, mid):
                        raise Crash()
            patch.setattr(database, 'transaction', abort)
        elif boundary in {'after_intent', 'after_receipt'}:
            patch.setattr(kernel.store, 'finish', lambda *a, **kw: (_ for _ in ()).throw(Crash()))
        else:
            patch.setattr(resident_intake_domain, 'deliver_resident_message_content', interrupt)
        with pytest.raises(Crash):
            kernel.execute(call, context)
    iid = kernel.store.find_instruction_id(caller=context.caller, instruction=call.instruction,
                                          request_key=call.idempotency_key)
    kernel.store.settle_interrupted(now='2026-11-29T00:00:00Z')
    with repo.state_store.database.read() as connection:
        assert (resident_prepared_inputs.read_row(connection, mid) is None) == (boundary == 'before_intent')
    if boundary == 'cancelled':
        repo.commit_user_message(family['steward'], repo.stored_message(family['steward'], mid))
        ok('CancelInput', {'resident_id': family['steward'], 'message_id': mid})
    before = _snapshot(family, mid)
    monkeypatch.setattr(resident_intake_domain, 'deliver_resident_message_content',
        lambda *a, **kw: pytest.fail('uncertain original call must not be replayed'))
    result = kernel.execute(call, context, instruction_id=iid)
    if preparing:
        assert result.status == 'failed' and result.error['commit_state'] == 'unknown'
    else:
        assert result.status == 'committed'
        assert result.result['resident_id'] == family['steward']
        assert result.result['message_id'] == mid
    assert result.instruction_id == iid and _snapshot(family, mid) == before
    if preparing:
        assert before['message'] is None and not before['accepted'] and not before['work']
    else:
        assert before['message']['message_id'] == mid
        assert before['message']['content_parts'] == args['message']['content_parts']
        assert len(before['accepted']) + sum(m['message_id'] == mid for m in before['messages']) == 1
    again = kernel.execute(call, context)
    assert again.instruction_id == iid and again.status == result.status
    if preparing:
        assert again.error['commit_state'] == 'unknown'
    else:
        assert again.result == result.result
    assert _snapshot(family, mid) == before


def test_recovery_never_redirects_frozen_task_to_replacement_role(real_family, monkeypatch):
    _, block = real_family; family = block['family']
    mid = 'msg_60000000000000000000000000000002'
    args = _summary_input(family, mid)
    ok('PrepareResidentInput', args, actor=family['facade'])
    before = _snapshot(family, mid)
    with monkeypatch.context() as patch:
        patch.setattr(resident_intake_domain, 'deliver_resident_message_content',
            lambda *a, **kw: pytest.fail('a different role cannot take over the frozen target'))
        refused = run('DeliverMessage', {**args, 'resident_id': family['router']}, actor=family['facade'])
    assert refused.status == 'failed' and refused.error['commit_state'] == 'not_committed'
    assert _snapshot(family, mid) == before
    assert ok('DeliverMessage', args, actor=family['facade'])['message_id'] == mid
    assert resident_conversation_stream.get_repository().message(family['router'], mid) is None
    accepted = _snapshot(family, mid)
    assert len(accepted['accepted']) == 1 and accepted['message']['content_parts'] == args['message']['content_parts']
