"""Summary reminders consume canonical acceptance, never regenerate an accepted ID.

:module: platform.core
"""
from copy import deepcopy

import pytest

from management_portal.society_service.resident import conversation_stream as resident_conversation_stream, held_infos as resident_held_infos
from management_portal.society_service.resident_context import work_summary as work
from management_portal.society_service.resident.message_contract import MessageIdentityConflict
from tests.support.resident_conversation_boundaries_test_support import repository  # noqa: F401

RID = 'resident_111111111111'
GAP = 'msg_00000000000000000000000000000001'


@pytest.fixture
def reminder_owner(repository, monkeypatch):
    original_statuses = repository.input_statuses_by_id

    def statuses(keys):
        result = original_statuses(keys)
        if (RID, GAP) in keys:
            result[(RID, GAP)] = {'state': 'completed', 'updated_at': '2026-11-19T01:00:00Z'}
        return result

    monkeypatch.setattr(repository, 'input_statuses_by_id', statuses)
    # Exercise the canonical receipt check even after a held info was consumed.
    monkeypatch.setattr(resident_held_infos, 'peek_many', lambda _records: {})
    return repository, lambda: work._work_summary_reminders({RID: {'resident_id': RID}}, {RID: [GAP]}).get(RID)


def accepted_message():
    return {'message_id': work.derived_message_identity(work.REMINDER_REF, RID, GAP),
            'role': 'user', 'author_id': 'alice', 'created_at': '2026-11-19T01:08:34Z',
            'business_ref': work.REMINDER_REF,
            'content_parts': [{'type': 'text', 'text': 'Record summary with expected_revision.'}]}


@pytest.mark.parametrize('holder', ['mailbox', 'trace'])
def test_accepted_reminder_is_not_rebuilt_after_template_change(reminder_owner, monkeypatch, holder):
    repository, generate = reminder_owner
    old = accepted_message()
    repository.accept_user_message(RID, old)
    if holder == 'trace':
        repository.commit_user_message(RID, old)
    before = deepcopy(repository.stored_message(RID, old['message_id']))
    monkeypatch.setattr(work, 'REMINDER', 'New instructions without expected_revision.')
    assert generate() is None
    assert generate() is None
    assert repository.stored_message(RID, old['message_id']) == before
    assert repository.input_statuses_by_id([(RID, GAP)])[(RID, GAP)]['state'] == 'completed'
    # The Mailbox identity rule remains strict, including a changed sender.
    for change in ({'content_parts': [{'type': 'text', 'text': work.REMINDER}]}, {'author_id': 'bob'}):
        with pytest.raises(MessageIdentityConflict):
            repository.validate_message_identity(RID, {**old, **change})


def test_unaccepted_reminder_retains_stable_identity_and_current_template(reminder_owner, monkeypatch):
    repository, generate = reminder_owner
    monkeypatch.setattr(work, 'REMINDER', 'Current instructions')
    expected = {'message_id': accepted_message()['message_id'],
                'content_parts': [{'type': 'text', 'text': 'Current instructions'}]}
    assert generate() == expected == generate()
    assert repository.stored_message(RID, expected['message_id']) is None


def test_unrelated_message_cannot_silently_satisfy_reminder(reminder_owner):
    repository, generate = reminder_owner
    old = {**accepted_message(), 'business_ref': 'another-business'}
    repository.accept_user_message(RID, old)
    with pytest.raises(MessageIdentityConflict):
        generate()
    assert repository.stored_message(RID, old['message_id'])['business_ref'] == 'another-business'


def test_receipt_without_message_cannot_generate_new_body(reminder_owner, monkeypatch):
    repository, generate = reminder_owner
    key = (RID, accepted_message()['message_id'])
    original = repository.input_statuses_by_id
    monkeypatch.setattr(repository, 'input_statuses_by_id', lambda keys: {
        **original(keys), **({key: {'state': 'completed'}} if key in keys else {})})
    with pytest.raises(MessageIdentityConflict):
        generate()


def test_owner_read_failure_is_not_treated_as_absence(reminder_owner, monkeypatch):
    repository, generate = reminder_owner
    def unavailable(_keys):
        raise OSError('owner unavailable')
    monkeypatch.setattr(repository.messages, 'stored_messages_many', unavailable)
    with pytest.raises(OSError, match='owner unavailable'):
        generate()
