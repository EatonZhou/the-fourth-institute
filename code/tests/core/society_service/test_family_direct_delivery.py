"""Addressed facade sends deliver before arrival/Router automation runs.

:module: platform.core
"""
from tests.support import society_publication_test_support as pub
from management_portal.society_service import relay_domain
from unittest.mock import Mock

import pytest

from tests.support.family_chat_preferences_test_support import family_chat, lineage, charters, future_creation_store  # noqa: F401
from tests.support.isa_test_support import ACTOR
from management_portal.society_service.family import chat_preferences as family_chat_preferences, facade as family_facade, role_intake as family_quota, direct_delivery as family_direct_delivery; from management_portal.society_service.lineage import message_events as lineage_message_events; from management_portal.society_service.resident import protocol as resident_protocol, conversation_stream as resident_conversation_stream, intake_domain as resident_intake_domain
REAL_DELIVER_INPUT = resident_protocol.deliver_resident_input
REAL_INTAKE = resident_intake_domain.deliver_resident_message_content


@pytest.mark.parametrize('nested', [False, True])
def test_solo_delivers_before_any_arrival_automation_and_replays_once(family_chat, monkeypatch, nested):
    monkeypatch.setattr(resident_protocol, 'deliver_resident_input', REAL_DELIVER_INPUT)
    monkeypatch.setattr(resident_intake_domain, 'deliver_resident_message_content', REAL_INTAKE)
    facade, member = family_chat
    target = member
    if nested:
        from tests.support.isa_test_support import ok
        inner = ok('Familize', {'lineage_id': facade['lineage_id'], 'resident_ids': [member]})
        target = inner['facade_resident_id']
        with pytest.raises(ValueError, match='实际对话成员'):
            family_chat_preferences.change(facade['resident_id'], ACTOR, target, 'solo', True)
    family_chat_preferences.change(facade['resident_id'], ACTOR, member, 'solo', True)
    monkeypatch.setattr(family_quota.execution_port, 'service', lambda: Mock(accounts=lambda: {'accounts': []}))
    repository = resident_conversation_stream.get_repository()
    observed = []

    def wake(record, mid=''):
        if nested and record['resident_id'] == target:
            assert family_facade.relay_source_of(target, mid) == (facade['resident_id'], payload['message']['message_id'])
            link = family_facade.relay_links(record)[mid]
            assert link['resident_id'] == member
            assert repository.message(member, link['message_id'])
            observed.append(mid)
        if record['resident_id'] == facade['resident_id']:
            link = family_facade.relay_links(facade)[mid]
            assert repository.message(target, link['message_id'])
            observed.append(mid)
        return True

    monkeypatch.setattr(lineage_message_events, 'wake_watchers', wake)
    payload = {'resident_id': facade['resident_id'], 'message': {
        'message_id': 'msg_' + 'a' * 32, 'content_parts': [{'type': 'text', 'text': 'direct request'}]}}
    first = resident_protocol.deliver_resident_input(payload, ACTOR)
    assert first['accepted']
    link = family_facade.relay_links(facade)[first['message_id']]
    assert link['resident_id'] == target
    if nested:
        from management_portal.society_service.resident import record_domain as resident_record_domain
        assert family_facade.relay_links(resident_record_domain.find_resident_for_admission(target))[link['message_id']]['resident_id'] == member
    assert repository.input_state(facade['resident_id'], first['message_id'])['state'] == 'completed'
    again = resident_protocol.deliver_resident_input(payload, ACTOR)
    assert again['message_id'] == first['message_id']
    assert len(repository.input_states(member)) == 1
    assert observed == ([link['message_id'], first['message_id']] if nested else [first['message_id']])


@pytest.mark.parametrize('state', ['cancelled', 'completed', 'failed'])
def test_terminal_source_never_direct_delivers(monkeypatch, state):
    from types import SimpleNamespace
    monkeypatch.setattr(resident_conversation_stream, 'get_repository', lambda: SimpleNamespace(
        input_state=lambda *a: {'state': state}))
    monkeypatch.setattr(relay_domain, 'relay_message', lambda *a: pytest.fail('terminal input relayed'))
    assert family_direct_delivery.deliver({'resident_id': 'resident_a'}, 'msg_a', ACTOR) is None


def test_failed_direct_attempt_does_not_reject_committed_send(monkeypatch):
    monkeypatch.setattr(family_direct_delivery, 'deliver', Mock(side_effect=PermissionError('revoked')))
    assert family_direct_delivery.resume({'resident_id': 'resident_a'}, 'msg_a', ACTOR) is None


@pytest.mark.parametrize("known_rollback", [False, True])
def test_restart_uses_original_facade_delivery_evidence(family_chat, monkeypatch, known_rollback):
    from management_portal.society_service import followup_tasks, outward_messages

    facade, member = family_chat
    rid = facade["resident_id"]
    mid = "msg_" + "9" * 32
    monkeypatch.setattr(resident_protocol, "deliver_resident_input", REAL_DELIVER_INPUT)
    monkeypatch.setattr(resident_intake_domain, "deliver_resident_message_content", REAL_INTAKE)
    monkeypatch.setattr(family_quota.execution_port, "service", lambda: Mock(accounts=lambda: {"accounts": []}))
    family_chat_preferences.change(rid, ACTOR, member, "solo", True)
    err = RuntimeError("isolated delivery interruption")
    if known_rollback:
        err.commit_state = "not_committed"
    attempts = Mock(side_effect=err)
    with monkeypatch.context() as patch:
        patch.setattr(outward_messages, "deliver_to_resident", attempts)
        resident_protocol.deliver_resident_input({"resident_id": rid, "message": {
            "message_id": mid, "content_parts": [{"type": "text", "text": "original"}]}}, ACTOR)
        assert attempts.call_count == 1
    key = followup_tasks.task_key("facade", [rid, mid])
    if known_rollback:
        assert pub.followup(key) is None
        assert pub.followup(key) is None
        assert family_facade.relay_links(facade)[mid]["resident_id"] == member
    else:
        monkeypatch.setattr(outward_messages, "deliver_to_resident", lambda *a, **kw: pytest.fail("unknown replayed"))
        assert pub.followup(key) > 0
        assert not family_facade.relay_links(facade, [mid])
