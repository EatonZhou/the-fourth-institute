"""Shared test fixtures for family task idempotency."""

import copy
import pytest
from management_portal.society_service.family import tasks as family_tasks; from management_portal.society_service.resident import conversation_stream as resident_conversation_stream, execution_work as resident_execution_work, intake_domain as resident_intake_domain, protocol as resident_protocol
from management_portal.society_service.resident.intake_domain import deliver_resident_message_content
from management_portal.society_service.resident.record_domain import find_resident
from tests.support.resident_delivery_test_support import REAL_DELIVER_RESIDENT_INPUT
from tests.support.family_tasks_test_support import configured_family


@pytest.fixture
def real_family(configured_family, monkeypatch):
    monkeypatch.setattr(resident_intake_domain, 'deliver_resident_message_content', deliver_resident_message_content)
    monkeypatch.setattr(resident_protocol, 'deliver_resident_input', REAL_DELIVER_RESIDENT_INPUT)
    return configured_family


def _snapshot(family, message_id):
    repository = resident_conversation_stream.get_repository()
    target = family['steward']
    return copy.deepcopy({
        'message': repository.message(target, message_id),
        'state': repository.input_state(target, message_id),
        'work': resident_execution_work.read(find_resident(target)),
        'messages': repository.read_messages(target),
        'accepted': repository.state_store.mailbox_entries([target], message_ids=[message_id]),
    })


def _summary_input(family, message_id, facts=None):
    """Render the installed duty once; freeze its exact message for API retries."""
    text = family_tasks.render(find_resident(family['steward']), 'summary', facts or {})
    return {'resident_id': family['steward'], 'business_ref': 'duty/family-work-summary',
            'message': {'message_id': message_id, 'content_parts': [{'type': 'text', 'text': text}]}}
