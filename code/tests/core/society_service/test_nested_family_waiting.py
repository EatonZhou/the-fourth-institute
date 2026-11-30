"""Nested Family requests expose admission waits rather than an executable queue.

:module: lineage.family
:design: decision_44cf587c1721
"""
from tests.support.family_quota_test_support import quota_family, team, owners, ACTOR, _record  # noqa: F401
from tests.support.family_test_support import set_role
from management_portal.society_service.family import facade as family_facade, quota as family_quota; from management_portal.society_service.resident import domain as resident_domain, conversation_stream as resident_conversation_stream
import pytest


@pytest.mark.parametrize('waiting', ['quota', 'scope'])
def test_outer_facade_exposes_inner_admission_wait(quota_family, monkeypatch, waiting):
    f = quota_family
    outer = f.spare
    set_role(outer, family_id='fbi_waitouter', actor=ACTOR)
    monkeypatch.setattr(family_facade, 'family_member_ids', lambda record:
                        {f.facade} if record['resident_id'] == outer else {f.member})
    from tests.support.isa_test_support import ok
    ok("UpdateFacadeMembers", {"resident_id": outer, "member_ids": [f.facade]}, actor=ACTOR)
    root = 'msg_1234567890abcdee'
    resident_domain.deliver_resident_message_content(outer, ACTOR, 'Check this request', message_id=root)
    first = family_quota.relay_message(outer, root, f.facade, ACTOR)
    assert first['status'] == 'relayed'
    kwargs = {'scope_gap':'missing specialist', 'reason':'ask steward'} if waiting == 'scope' else {}
    held = family_quota.relay_message(f.facade, first['message_id'], f.member, ACTOR, **kwargs)
    assert held['status'] == ('waiting_for_steward' if waiting == 'scope' else 'relayed')
    repo = resident_conversation_stream.get_repository()
    shown = family_facade.project_messages(_record(outer), [repo.message(outer, root)], input_states={root:'completed'})
    if waiting == 'quota':
        assert family_facade.relay_links(_record(f.facade))[first['message_id']]['resident_id'] == f.member
        return
    assert shown[0]['relay']['state'] == 'scope_review'
    # Actions still target the request held by the inner facade, not an unaccepted member copy.
    assert shown[0]['relay']['resident_id'] == f.facade
    assert shown[0]['relay']['message_id'] == first['message_id']
    assert repo.input_state(f.facade, first['message_id'])['state'] == 'queued'
