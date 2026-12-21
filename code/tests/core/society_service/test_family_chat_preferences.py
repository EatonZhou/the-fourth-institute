"""Personal Family Mute and Solo controls.

:module: lineage.team
:importance: P1
"""

from tests.support.family_familize_test_support import charters  # noqa: F401 - fixture dependencies
from tests.support.lineage_lifecycle_test_support import lineage  # noqa: F401 - fixture dependencies
from tests.support.resident_creation_test_support import future_creation_store  # noqa: F401 - fixture dependencies
from tests.support.family_chat_preferences_test_support import family_chat
from tests.support.runtime_configuration_support import configure_runtime, configure_service_mode, configure_socket, configure_option
from management_common.runtime_configuration import configuration
from pathlib import Path
import pytest
from management_portal.society_service.family import facade as family_facade, routing_policy
from tests.support.isa_test_support import ACTOR
from tests.support.resident_delivery_test_support import REAL_DELIVER_RESIDENT_INPUT
from management_portal.society_service.resident import intake_domain

REAL_INTAKE = intake_domain.deliver_resident_message_content


def freeze_request(facade, message):
    from management_portal.society_service.family import chat_storage
    from management_portal.society_service.state_store import get_lineage_data_store

    get_lineage_data_store().database.write(lambda conn: chat_storage.capture(
        conn, facade["resident_id"], message["author_id"], message["message_id"]))
    return message


def test_preferences_are_personal_and_controls_are_independent(family_chat):
    from management_portal.society_service import changes
    from management_portal.society_service.family import chat_preferences as p
    f, m = family_chat
    with changes.collect_changes() as events:
        p.change(f['resident_id'], ACTOR, m, 'mute', True)
    assert events == [('resident', f['resident_id'], 'family_preferences', {'kind': 'changed'})]
    assert p.read(f, ACTOR)['muted_member_ids'] == [m]
    assert p.allowed(f, p.read(f, ACTOR)) == []
    assert p.read(f, 'someone-else')['muted_member_ids'] == []
    p.change(f['resident_id'], ACTOR, m, 'mute', True)
    assert p.allowed(f, p.read(f, ACTOR)) == []
    p.change(f['resident_id'], ACTOR, m, 'solo', True)
    assert p.read(f, ACTOR)['solo_member_id'] == m
    assert p.allowed(f, p.read(f, ACTOR)) == [m]
    p.change(f['resident_id'], ACTOR, m, 'mute', True)
    assert p.read(f, ACTOR)['solo_member_id'] == m
    p.change(f['resident_id'], ACTOR, m, 'solo', False)
    assert p.allowed(f, p.read(f, ACTOR)) == []
    assert p.read(f, ACTOR)['muted_member_ids'] == [m]
    with pytest.raises(ValueError):
        p.change(f['resident_id'], ACTOR, f['resident_id'], 'solo', True)

def test_personal_preferences_do_not_broadcast_active_agent_updates():
    from unittest.mock import Mock
    from management_portal.society_service.server import SocietyServiceServer

    service = Mock(projections_enabled=True)
    resident_id = "resident_111111111111"
    SocietyServiceServer._apply_change(service, "resident", resident_id, "family_preferences")
    service.publisher.publish.assert_not_called()
    SocietyServiceServer._apply_change(service, "resident", resident_id, "runtime")
    service.publisher.publish.assert_called_once_with(
        "portal.projection.changed.active-agents.snapshot",
        {"kind": "changed", "fields": [resident_id], "scope": "runtime"},
    )


def test_admission_snapshot_survives_later_toggle(family_chat):
    from management_portal.society_service.family import chat_preferences as p
    f, m = family_chat
    msg = {'message_id': 'msg_chat_1', 'author_id': ACTOR}
    from management_portal.society_service.family import chat_storage
    from management_portal.society_service.state_store import get_lineage_data_store
    get_lineage_data_store().database.write(lambda conn: chat_storage.capture(conn, f["resident_id"], ACTOR, msg["message_id"]))
    p.change(f['resident_id'], ACTOR, m, 'mute', True)
    assert p.allowed(f, family_facade.routing_snapshot(f, msg)) == [m]
    with get_lineage_data_store().database.transaction() as conn:
        assert not conn.execute("SELECT 1 FROM family_chat_inputs WHERE facade_id=%s AND message_id=%s",
                                (f["resident_id"], msg["message_id"])).fetchone()
        chat_storage.capture(conn, f["resident_id"], ACTOR, 'msg_chat_2')
    assert p.allowed(f, family_facade.routing_snapshot(f, {**msg, 'message_id': 'msg_chat_2'})) == []


@pytest.mark.parametrize('solo_at_admission', [False, True])
def test_unrelayed_status_matches_frozen_solo_target(family_chat, solo_at_admission, monkeypatch):
    """The first waiting projection must not announce Router work for Solo.

    A later toggle cannot change either the destination or the displayed phase
    of an already admitted request.
    """
    from management_portal.society_service.family import chat_preferences as p; from management_portal.society_service.resident import domain as resident_domain, conversation_stream as resident_conversation_stream
    f, m = family_chat
    if solo_at_admission:
        p.change(f['resident_id'], ACTOR, m, 'solo', True)
    mid = 'msg_0000000000000331'
    resident_domain.deliver_resident_message_content(f['resident_id'], ACTOR, 'new topic', message_id=mid)
    repository = resident_conversation_stream.get_repository()

    def shown():
        message = repository.message(f['resident_id'], mid)
        return family_facade.project_snapshot(f, {
            'messages': [message], 'input_states': [{'message_id': mid, 'state': 'queued'}],
            'state': {'work_state': 'queued'},
        })

    from management_portal.society_service.family import chat_storage
    def unexpected_capture(*args):
        pytest.fail('Reading the conversation attempted to freeze routing preferences')
    monkeypatch.setattr(chat_storage, 'capture', unexpected_capture)
    before = shown()
    relay = before['messages'][0]['relay']
    assert relay['state'] == ('delivering' if solo_at_admission else 'routing')
    assert before['state']['work_phase'] == ('family_waiting' if solo_at_admission else 'family_routing')
    if solo_at_admission:
        assert relay['resident_id'] == relay['solo_member_id'] == m
    p.change(f['resident_id'], ACTOR, m, 'solo', not solo_at_admission)
    after = shown()
    assert after['messages'][0]['relay'] == relay
    assert after['state']['work_phase'] == before['state']['work_phase']

def test_mute_hides_entire_round_and_nested_replies(family_chat):
    from management_portal.society_service.family import chat_preferences as p
    f, m = family_chat
    rows = [{'message_id':'q','relay':{'resident_id':'child','via':[{'resident_id':m}]}},
            {'message_id':'a','family_reply':{'resident_id':'child','via':[{'resident_id':m}], 'request_message_id':'q'}, 'content_parts':[{'type':'async_questions'}]},
            {'message_id':'unrouted','role':'user'}]
    p.change(f['resident_id'], ACTOR, m, 'mute', True)
    p.change(f['resident_id'], ACTOR, m, 'mute', True)
    assert p.filter_messages(f, ACTOR, rows) == rows[-1:]
    assert p.filter_messages(f, 'someone-else', rows) == rows
    p.change(f['resident_id'], ACTOR, m, 'mute', False)
    assert p.filter_messages(f, ACTOR, rows) == rows

def test_direct_route_and_relay_validation_respect_solo_and_mute(family_chat, monkeypatch):
    from management_portal.society_service.family import chat_preferences as p
    f, m = family_chat
    monkeypatch.setattr(routing_policy, 'quoted_member', lambda *a: '')
    p.change(f['resident_id'], ACTOR, m, 'solo', True)
    msg = freeze_request(f, {'message_id': 'msg_direct', 'author_id': ACTOR})
    assert family_facade.direct_member(f, msg) == m
    p.validate_target(f, msg, m)
    with pytest.raises(ValueError, match='Solo/Mute'):
        p.validate_target(f, msg, f['resident_id'])
    # Later Mute cannot change this input's frozen destination, nor override Solo.
    p.change(f['resident_id'], ACTOR, m, 'mute', True)
    p.validate_target(f, msg, m)
    p.validate_target(f, freeze_request(f, {**msg, 'message_id':'msg_new_solo'}), m)
    p.change(f['resident_id'], ACTOR, m, 'solo', False)
    with pytest.raises(ValueError, match='Solo/Mute'):
        p.validate_target(f, freeze_request(f, {**msg, 'message_id':'msg_new'}), m)

def test_real_admission_freezes_routing_and_projection_uses_viewer(family_chat):
    from management_portal.society_service.family import chat_preferences as p; from management_portal.society_service.resident import domain as resident_domain, conversation_stream as resident_conversation_stream, protocol as resident_protocol
    f, m = family_chat
    mid = 'msg_0000000000000111'
    resident_domain.deliver_resident_message_content(f['resident_id'], ACTOR, 'before mute', message_id=mid)
    p.change(f['resident_id'], ACTOR, m, 'mute', True)
    message = resident_conversation_stream.get_repository().message(f['resident_id'], mid)
    assert family_facade.routing_snapshot(f, message)['muted_member_ids'] == []
    snap = resident_protocol.get_resident_conversation_snapshot(f['resident_id'], ACTOR)
    assert snap['family_facade']['chat_preferences']['muted_member_ids'] == [m]


def test_quota_closed_solo_target_accepts_original_request_into_its_queue(family_chat, monkeypatch):
    from management_portal.society_service import followup_tasks, relay_domain, resident_quota_intake
    from management_portal.society_service.domain_ports import resident_domain_port
    from management_portal.society_service.family import chat_preferences, direct_delivery, maintenance
    from management_portal.society_service.resident import conversation_stream, domain, input_queue_domain, record_domain

    facade, member = family_chat
    fid = facade["resident_id"]
    monkeypatch.setattr(resident_domain_port, "deliver_resident_input", REAL_DELIVER_RESIDENT_INPUT)
    monkeypatch.setattr(resident_quota_intake, "recheck_quota_closed_intake", lambda record: False)
    monkeypatch.setattr(resident_domain_port, "recheck_quota_closed_intake", lambda record: False)
    monkeypatch.setattr(intake_domain, "deliver_resident_message_content", REAL_INTAKE)
    monkeypatch.setattr(maintenance, "send", lambda *args: pytest.fail("Solo quota wait dispatched Steward"))
    monkeypatch.setattr(followup_tasks, "wake", lambda *_: None)
    with record_domain.state_lock(member, transactional=True):
        record = record_domain.find_resident_canonical(member)
        input_queue_domain.commit_resident_intake_state(record, "closed", quota_close=True)
    chat_preferences.change(fid, ACTOR, member, "solo", True)
    mid = "msg_0000000000000772"
    domain.deliver_resident_message_content(fid, ACTOR, "solo quota retry", message_id=mid)
    chat_preferences.change(fid, ACTOR, member, "solo", False)
    assert relay_domain.check_target(fid, member, ACTOR)["status"] == "unavailable"
    assert relay_domain.check_target(fid, member, ACTOR, message_id=mid) == {
        "status": "ready", "reason": "quota_threshold",
    }
    delivery = direct_delivery.deliver(facade, mid, ACTOR)
    assert delivery and delivery["status"] == "relayed"
    link = family_facade.relay_links(facade, [mid])[mid]
    assert link["resident_id"] == member
    repo = conversation_stream.get_repository()
    assert repo.input_state(member, link["message_id"])["state"] == "queued"
    family = {"facade": fid, "steward": family_facade.family_steward_id(facade), "lineage_id": facade["lineage_id"]}
    item = {"resident_id": member, "message_id": link["message_id"], "family_id": facade["family"]["family_id"]}
    assert maintenance.recover(repo.state_store.database, repo, item, family, {
        member: {"intake_state": "closed"}, fid: {"intake_state": "open"},
    }) == "waiting"

def test_projection_includes_outward_history_and_queue_ownership(family_chat):
    from management_portal.society_service.family import chat_preferences as p
    f, m = family_chat
    p.change(f['resident_id'], ACTOR, m, 'solo', True)
    rows = [{'message_id':'q', 'relay':{'resident_id':m}},
            {'message_id':'old', 'family_history':{'resident_id':m}},
            {'message_id':'out', 'origin':{'initiated_by':{'id':m}}},
            {'message_id':'new', 'relay':{'resident_id': 'resident_other_member'}},
            {'message_id':'global'}]
    # A different current direct member's round is outside the Solo view.
    from unittest.mock import patch
    snapshot = {'family_facade':{}, 'messages':rows,
                'queue':{'items':[{'message_id': 'q'}, {'message_id':'new'}]},
                'input_states':[{'message_id':'q'}, {'message_id':'new'}]}
    with patch.object(family_facade, 'family_member_ids', return_value={m, 'resident_other_member'}):
        result = p.project(f, ACTOR, snapshot)
    assert [row['message_id'] for row in result['messages']] == ['q','old','out','global']
    assert result['queue']['items'] == result['input_states'] == [{'message_id':'q'}]


def test_mute_allows_explicit_quote_but_blocks_automatic_continuation(family_chat, monkeypatch):
    from management_portal.society_service.family import chat_preferences as p
    f, m = family_chat
    p.change(f['resident_id'], ACTOR, m, 'mute', True)
    monkeypatch.setattr(routing_policy, 'quoted_member', lambda *_: '')
    monkeypatch.setattr(routing_policy, 'continued_member', lambda *_: m)
    msg = freeze_request(f, {'message_id':'msg_auto', 'author_id':ACTOR})
    assert family_facade.direct_member(f, msg) == ''
    with pytest.raises(ValueError, match='Mute'):
        p.validate_target(f, msg, m)
    monkeypatch.setattr(routing_policy, 'quoted_member', lambda *_: m)
    explicit = freeze_request(f, {**msg, 'message_id':'msg_explicit'})
    assert family_facade.direct_member(f, explicit) == m
    p.validate_target(f, explicit, m)


def test_question_answer_keeps_original_owner_despite_solo(family_chat, monkeypatch):
    from management_common.async_questions import ANSWER_PART
    from management_portal.society_service.family import chat_preferences as p
    f, m = family_chat
    p.change(f['resident_id'], ACTOR, m, 'solo', True)
    original = 'resident_original_question_owner'
    monkeypatch.setattr(routing_policy, 'quoted_member', lambda *a: original)
    message = {'message_id':'msg_answer', 'author_id':ACTOR,
               'content_parts':[{'type':ANSWER_PART, 'source_message_id':'msg_questions'}]}
    assert family_facade.direct_member(f, message) == original
    p.validate_target(f, message, original)


def test_solo_can_switch_and_clear_after_member_leaves(family_chat, monkeypatch):
    from management_portal.society_service.family import chat_preferences as p
    f, m = family_chat
    second = 'resident_other_member'
    real_members = family_facade.family_member_ids
    monkeypatch.setattr(family_facade, 'family_member_ids', lambda *_: {m, second})
    p.change(f['resident_id'], ACTOR, m, 'solo', True)
    assert p.change(f['resident_id'], ACTOR, second, 'solo', True)['solo_member_id'] == second
    monkeypatch.setattr(family_facade, 'family_member_ids', real_members)
    assert p.allowed(f, p.read(f, ACTOR)) == []
    assert p.change(f['resident_id'], ACTOR, second, 'solo', False)['solo_member_id'] == ''







from tests.support.permission_test_support import Fact, permissions  # noqa: E402,F401


def test_viewers_change_only_their_own_preferences_through_isa(family_chat, permissions):
    from tests.support.isa_test_support import ok, run
    f, m = family_chat
    facade_id = f['resident_id']
    permissions.place(Fact('resident', facade_id))
    for user in ['chat-alice', 'chat-bob']:
        permissions.grant(user, facade_id, '@read')
    args = dict(resident_id=facade_id, member_id=m, control='mute', enabled=True)
    assert run('UpdateFamilyChatPreferences', args, actor='chat-alice').status != 'committed'
    permissions.grant('chat-alice', facade_id, '@write')
    ok('UpdateFamilyChatPreferences', args, actor='chat-alice')
    assert ok('GetFamilyChatPreferences', {'resident_id':facade_id}, actor='chat-alice')['muted_member_ids'] == [m]
    assert ok('GetFamilyChatPreferences', {'resident_id':facade_id}, actor='chat-bob')['muted_member_ids'] == []
    assert run('UpdateFamilyChatPreferences', {**args, 'control':'exclude'}, actor='chat-alice').status != 'committed'
    ok('UpdateFamilyChatPreferences', {**args, 'control':'solo'}, actor='chat-alice')
    assert ok('GetFamilyChatPreferences', {'resident_id':facade_id}, actor='chat-alice') == {
        'muted_member_ids':[m], 'solo_member_id':m}
    assert run('UpdateFamilyChatPreferences', {**args, 'actor':'chat-bob'}, actor='chat-alice').status != 'committed'
    permissions.deny('chat-alice', facade_id, '@write')
    assert run('UpdateFamilyChatPreferences', args, actor='chat-alice').status != 'committed'
