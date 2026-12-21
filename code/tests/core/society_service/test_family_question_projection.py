"""Facade question cards retain the worker's request and answer channel.

:module: resident.conversation
"""

from tests.support.family_facade_test_support import facade  # noqa: F401 - fixture dependencies

from tests.support.family_question_projection_test_support import question_round
import pytest

from management_common.async_questions import question_message_parts
from management_portal.society_service.family import facade as family_facade; from management_portal.society_service.resident import input_queue_domain as resident_input_queue_domain, protocol as resident_protocol
from management_portal.society_service.resident.questions import prepare_question_answer
from tests.support.family_facade_test_support import MEMBER
from tests.support.resident_execution_test_support import input_delivery, resident_record  # noqa: F401
from tests.support.prepared_family_approval_test_support import approval, delivery_resident, future_creation_store  # noqa: F401




def test_facade_projects_native_question_and_current_answer_status(question_round):
    facade, repo, outer, inner, message, _, save = question_round
    shown = family_facade.project_messages(facade, [outer])
    card = next(m for m in shown if m['message_id'] == message['message_id'])
    assert card['family_reply']['resident_id'] == MEMBER
    assert card['family_reply']['request_message_id'] == outer['message_id']
    assert card['content_parts'][0]['status'] == 'pending'
    save('userInputResponse', status='answered', answers={'scope': {'answers': ['定向']}})
    updated = family_facade.project_messages(facade, [outer])[-1]
    assert updated['content_parts'][0]['status'] == 'answered'
    assert family_facade.projected_reply(facade, message['message_id'])['content_parts'][0]['status'] == 'answered'


def test_facade_answer_uses_worker_control_without_member_manage_permission(question_round):
    facade, repo, outer, inner, message, service, _ = question_round
    payload = {'message_id': message['message_id'], 'answers': {'scope': {'answers': ['定向']}}}
    result = resident_protocol.respond_resident_user_input(facade['resident_id'], 'CASE-A', payload)
    assert result['status'] == 'answered'
    assert service.append_input.call_args.args == ('execution-' + '2' * 24,)
    assert service.append_input.call_args.kwargs['expected_turn_id'] == 'turn-native'
    assert service.append_input.call_args.kwargs['actor'] == 'CASE-A'
    with pytest.raises((PermissionError, KeyError)):
        resident_protocol.respond_resident_user_input(facade['resident_id'], 'someone-else', payload)


def test_facade_rejects_unrelated_or_cancelled_questions(question_round):
    facade, repo, outer, inner, message, service, _ = question_round
    payload = {'message_id': message['message_id'], 'answers': {'scope': {'answers': ['定向']}}}
    repo.set_input_state(MEMBER, inner['message_id'], 'cancelled')
    repo.set_input_state(facade['resident_id'], outer['message_id'], 'cancelled')
    with pytest.raises(ValueError):
        resident_protocol.respond_resident_user_input(facade['resident_id'], 'CASE-A', payload)
    unrelated = {**message, 'message_id': 'msg_unrelated_question', 'reply_to_message_id': 'msg_other_input'}
    repo.append_message(MEMBER, unrelated)
    with pytest.raises(ValueError):
        resident_protocol.respond_resident_user_input(facade['resident_id'], 'CASE-A', {**payload, 'message_id': unrelated['message_id']})
    service.append_input.assert_not_called()


def test_facade_async_card_keeps_original_answer_identity_and_route(question_round):
    facade, repo, outer, inner, _, _, _ = question_round
    message = resident_input_queue_domain.build_message('agent', '', MEMBER)
    message['reply_to_message_id'] = inner['message_id']
    message['content_parts'] = question_message_parts('', [{'question_index': 0, 'title': 'Which scope?', 'options': ['Small', 'All']}], MEMBER, message['message_id'])
    repo.append_message(MEMBER, message)
    card = family_facade.project_messages(facade, [outer])[-1]
    part = card['content_parts'][0]
    answer = {'message_id': part['answer_message_id'], 'content_parts': [
        {'type': 'async_question_answer', 'source_message_id': card['message_id'],
         'answers': [{'question_index': 0, 'answer': 'Small'}]}]}
    _, checked = prepare_question_answer(facade['resident_id'], answer, repo, facade=facade)
    assert checked['message_id'] == part['answer_message_id']
    assert checked['content_parts'][1]['source_message_id'] == message['message_id']
    assert family_facade.relayed_reply(facade, message['message_id'])['worker_id'] == MEMBER


@pytest.mark.parametrize("answer_kind", ["approve", "decline"])
def test_member_permission_approval_cannot_be_silently_delivered_without_credentials(approval, answer_kind):
    from copy import deepcopy
    from management_common.async_questions import CREDENTIAL_DECLINE
    from tests.support.isa_test_support import run
    user, permissions, repo, args, credential, _, _ = approval
    facade_id, worker_id, mid = args['resident_id'], credential['principal_id'], credential['message_id']
    if answer_kind == 'decline':
        args = deepcopy(args)
        args['message']['content_parts'][0]['text'] = CREDENTIAL_DECLINE
        args['message']['content_parts'][1]['answers'][0]['answer'] = CREDENTIAL_DECLINE
        assert run('DeliverMessage', args, actor=user).raise_for_error()['accepted']
        assert not permissions.holds(worker_id, '@full', '@operations')
    else:
        assert run('DeliverMessage', args, actor=user, key='unprepared').status == 'failed'
        assert repo.message(facade_id, mid) is None and repo.message(worker_id, mid) is None
        prepared = run('PrepareResidentInput', args, actor=user).raise_for_error()
        assert prepared['credential_recipient_id'] == worker_id
        assert prepared['credential_message_id'] == mid
        assert run('DeliverMessage', args, actor=user, key='missing-credential').status == 'failed'
        assert repo.message(facade_id, mid) is None and repo.message(worker_id, mid) is None
        assert run('CreateTemporaryCredential', {**credential, 'principal_id': facade_id}, actor=user).status == 'failed'
        assert run('CreateTemporaryCredential', credential, actor=user).raise_for_error()['state'] == 'pending'
        assert not permissions.holds(worker_id, '@full', '@operations')
        assert run('DeliverMessage', args, actor=user, key='approved').raise_for_error()['accepted']
        assert permissions.holds(worker_id, '@full', '@operations')
        assert not permissions.holds(facade_id, '@full', '@operations')
    accepted = repo.message(facade_id if answer_kind == 'decline' else worker_id, mid)
    assert accepted['author_id'] == user
    assert accepted['content_parts'][1]['answers'] == args['message']['content_parts'][1]['answers']



def test_facade_closes_member_question_without_sending_or_stopping_work(question_round):
    facade, repo, outer, inner, _, service, _ = question_round
    facade_id = facade['resident_id']
    message = resident_input_queue_domain.build_message('agent', '', MEMBER)
    message['reply_to_message_id'] = inner['message_id']
    message['content_parts'] = question_message_parts('', [{
        'question_index': 0, 'title': 'Paste the repair result', 'options': [],
    }], MEMBER, message['message_id'])
    repo.append_message(MEMBER, message)
    answer_id = message['content_parts'][0]['answer_message_id']
    payload = {'message_id': message['message_id'], 'action': 'cancel'}
    messages_before = {rid: repo.read_messages(rid) for rid in [facade_id, MEMBER]}
    queues_before = repo.queues([facade_id, MEMBER])
    # The user can manage the facade only. No arbitrary member question may be closed.
    with pytest.raises((PermissionError, KeyError)):
        resident_protocol.respond_resident_user_input(facade_id, 'someone-else', payload)
    unrelated = resident_input_queue_domain.build_message('agent', '', MEMBER)
    unrelated['reply_to_message_id'] = 'msg_unrelated_input'
    unrelated['content_parts'] = question_message_parts('', [{
        'question_index': 0, 'title': 'Unrelated question', 'options': [],
    }], MEMBER, unrelated['message_id'])
    repo.append_message(MEMBER, unrelated)
    messages_before[MEMBER] = repo.read_messages(MEMBER)
    with pytest.raises(ValueError):
        resident_protocol.respond_resident_user_input(facade_id, 'CASE-A', {
            **payload, 'message_id': unrelated['message_id'],
        })
    for _ in range(2):
        assert resident_protocol.respond_resident_user_input(facade_id, 'CASE-A', payload) == {'status': 'cancelled'}
    assert repo.question_set_state(MEMBER, message['message_id']) == 'closed'
    assert repo.question_set_state(MEMBER, unrelated['message_id']) == 'open'
    projected = family_facade.projected_reply(facade, message['message_id'])
    assert projected['content_parts'][0]['state'] == 'closed'
    assert projected['content_parts'][0]['answer_message_id'] == answer_id
    with pytest.raises(KeyError):
        repo.input_state(MEMBER, answer_id)
    assert repo.input_state(MEMBER, inner['message_id'])['state'] == 'running'
    assert repo.queues([facade_id, MEMBER]) == queues_before
    assert {rid: repo.read_messages(rid) for rid in [facade_id, MEMBER]} == messages_before
    assert repo.message(MEMBER, answer_id) is None
    assert repo.message(facade_id, answer_id) is None
    service.append_input.assert_not_called()


def test_direct_answer_continues_the_projected_question(question_round, monkeypatch):
    facade, repo, outer, inner, _, _, _ = question_round
    build = resident_input_queue_domain.build_message
    question = build('agent', '', MEMBER)
    question['reply_to_message_id'] = inner['message_id']
    question['content_parts'] = question_message_parts(
        '', [{'question_index': 0, 'title': 'Scope?', 'options': ['Small']}], MEMBER, question['message_id'])
    repo.append_message(MEMBER, question)
    slot = question['content_parts'][0]['answer_message_id']
    repo.set_input_state(MEMBER, slot, 'cancelled', error={'code': 'queue_withdrawn'})
    def snapshot():
        return {m['message_id']: m for m in family_facade.project_messages(facade, [outer])}

    assert snapshot()[question['message_id']]['content_parts'][0]['state'] == 'withdrawn'
    assert repo.question_set_state(MEMBER, question['message_id']) == 'open'
    content, checked = prepare_question_answer(MEMBER, {'message_id': slot, 'content_parts': [{
        'type': 'async_question_answer', 'source_message_id': question['message_id'],
        'answers': [{'question_index': 0, 'answer': 'Small'}]}]}, repo)
    answer = build('user', content, inner['author_id'], message_id=slot, content_parts=checked['content_parts'])
    repo.append_message(MEMBER, answer)
    after = build('agent', 'Work after the answer', MEMBER)
    repo.append_message(MEMBER, {**after, 'reply_to_message_id': slot})
    other = build('user', content, inner['author_id'])
    repo.append_message(MEMBER, other)
    private = build('agent', 'Separate direct work', MEMBER)
    repo.append_message(MEMBER, {**private, 'reply_to_message_id': other['message_id']})
    shown = snapshot()
    assert shown[question['message_id']]['content_parts'][0]['state'] == 'answered'
    assert shown[after['message_id']]['family_reply']['request_message_id'] == outer['message_id']
    assert private['message_id'] not in shown
    assert family_facade.projected_reply(facade, private['message_id']) is None
    single = family_facade.projected_reply(facade, after['message_id'])
    assert single['family_reply'] == shown[after['message_id']]['family_reply']
    # A change on the direct answer wakes the facade of the request that asked it.
    mark = family_facade.relay_mark(facade['resident_id'], outer['message_id'])
    read_ref = repo.message_business_ref
    monkeypatch.setattr(repo, 'message_business_ref', lambda owner, mid:
                        mark if (owner, mid) == (MEMBER, inner['message_id']) else read_ref(owner, mid))
    family_facade._UNMARKED.pop((MEMBER, inner['message_id']), None)
    event = {'resident_id': MEMBER, 'event_type': 'conversation.message.appended', 'payload': {'message': after}}
    event['payload']['message'] = {**after, 'reply_to_message_id': slot}
    assert facade['resident_id'] in family_facade.projection_targets(event)
