"""Shared test fixtures for family question projection."""

from unittest.mock import Mock
import pytest
from management_common.provider.user_input import content_part
from management_portal.society_service.family.relay_marks import relay_mark
from management_portal.society_service import execution_client; from management_portal.society_service.family import facade as family_facade; from management_portal.society_service.resident import access as resident_access, conversation_stream as resident_conversation_stream, input_queue_domain as resident_input_queue_domain
from tests.support.family_facade_test_support import facade, MEMBER, _register_test_member  # noqa: F401
from tests.support.codex_user_input_test_support import request_params


@pytest.fixture
def question_round(facade, monkeypatch):
    _register_test_member(facade, 'Question worker')
    repo = resident_conversation_stream.get_repository()
    facade_id = facade['resident_id']
    outer = resident_input_queue_domain.build_message('user', 'Check this', 'CASE-A')
    inner = resident_input_queue_domain.build_message('user', 'Check this', 'CASE-A')
    inner['business_ref'] = relay_mark(facade_id, outer['message_id'])
    repo.append_message(facade_id, outer)
    repo.append_message(MEMBER, inner)
    repo.set_input_state(facade_id, outer['message_id'], 'queued')
    repo.set_input_state(MEMBER, inner['message_id'], 'running')
    family_facade.complete_relay((facade_id, outer['message_id']), MEMBER, inner['message_id'])
    native = {'request_id': '3' * 32, 'thread_id': 'thread-native', 'turn_id': 'turn-native',
              'item_id': 'item-native', 'is_blocking': True, 'status': 'pending', 'questions': request_params()['questions']}
    execution_id = 'execution-' + '2' * 24
    from management_portal.execution.agent_data.data_store import get_agent_data_store
    def save_native(kind='userInputRequest', **extra):
        part = content_part({'type': kind, 'user_input': {**native, **extra}}, execution_id)
        get_agent_data_store().put_segment(segment_id=part['segment_id'], segment_type='tool', content=part,
            content_type='application/json', created_by_agent_id=MEMBER, created_by_actor_ref=MEMBER,
            performed_by_actor_ref=MEMBER, execution_id=execution_id)
        return part
    part = save_native()
    message = resident_input_queue_domain.build_message('agent', '', MEMBER, content_parts=[part])
    message['reply_to_message_id'] = inner['message_id']
    repo.append_message(MEMBER, message)
    service = Mock()
    service.client = execution_client.service().client
    service.append_input.return_value = {'status': 'delivered'}
    monkeypatch.setattr(execution_client, 'service', lambda: service)
    monkeypatch.setattr(resident_access, 'can_manage_resident', lambda record, actor, **kw:
                        record['resident_id'] == facade_id and actor == 'CASE-A')
    return facade, repo, outer, inner, message, service, save_native
