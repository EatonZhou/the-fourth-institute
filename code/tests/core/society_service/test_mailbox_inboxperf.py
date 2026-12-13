"""Mailbox group lookups for a Family page covering several Residents.

:module: resident.session
"""
from unittest.mock import Mock

from management_portal.society_service.resident.mailbox import InputProjection
from tests.support.cross_owner_storage_test_support import owners  # noqa: F401
from tests.support.family_mailbox_projection_test_support import grouped_family  # noqa: F401
from tests.support.team_workflow_test_support import team  # noqa: F401


def test_batch_membership_only_for_requested_pairs(grouped_family, monkeypatch):
    case = grouped_family
    repository = case.repository
    database = repository.state_store.mailboxes.database
    read = Mock(wraps=database.read)
    first, second = case.originals
    member = (case.member_id, first)
    # second actually belongs to this group on the member. Request it only
    # on the facade so that independent resident/message filters would leak it.
    other = (case.facade_id, second)
    source = (case.facade_id, case.requests[0]["message_id"])
    with monkeypatch.context() as patch:
        patch.setattr(database, "read", read)
        assert InputProjection([], repository).groups == {}
        assert read.call_count == 0
        page = InputProjection([member, other, member, source], repository)
    assert page.groups == {member: case.group_id}
    assert page.read_requests == [member, other, source, (case.member_id, case.group_id)]
    states = page.states()
    assert states[member]["grouped_into_message_id"] == case.group_id
    assert not states[source].get("grouped_into_message_id")
    assert read.call_count == 1
