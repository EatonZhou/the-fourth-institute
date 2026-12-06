"""Mobile membership and direct delivery use real isolated Family lifecycle facts.

:module: platform.core
"""
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest

from tests.support.personal_assistant_test_support import personal, future_creation_store, charters  # noqa: F401
from management_portal.society_service import personal_phone_assistant as phone; from management_portal.society_service.resident import record_domain as records, runtime_domain as resident_runtime_domain, protocol as resident_protocol, intake_domain as resident_intake_domain, conversation_stream as resident_conversation_stream; from management_portal.society_service.family import routing_policy, facade as family_facade, chat_preferences as prefs, role_intake as family_quota
REAL_DELIVER = resident_protocol.deliver_resident_input
REAL_INTAKE = resident_intake_domain.deliver_resident_message_content


@pytest.mark.parametrize("with_phone", [False, True])
def test_family_projection_reads_text_creation_receipts(personal, with_phone, monkeypatch):
    """Current creation receipts preserve Family projection and conversation identity."""
    from management_portal.society_service.lineage import aggregate as lineage_aggregate
    from management_portal.society_service.state_store import get_lineage_data_store

    _, entry = personal
    facade = records.find_resident(entry['resident_id'])
    phone_id = phone.ensure(facade, 'newcomer') if with_phone else None
    graph = lineage_aggregate.read_lineage(facade['lineage_id'], actor='newcomer')
    family = next(block['family'] for block in graph['function_blocks'] if block.get('family'))
    assert family.get('phone_assistant_id') == phone_id
    monkeypatch.setattr(phone, 'ensure', lambda *args: pytest.fail('Chat read tried to provision a Resident'))
    message = {'message_id': 'msg_mobile', 'author_id': 'newcomer', 'origin': {'channel': {'kind': 'weixin'}}}
    current = records.find_resident(entry['resident_id'])
    assert family_facade.direct_member(current, message, projection=True) == (phone_id or '')
    snapshot = resident_protocol.get_resident_conversation_snapshot(
        facade['resident_id'], 'newcomer', history_limit=1)
    assert snapshot['resident']['resident_id'] == facade['resident_id']
    # Catalog hydration uses the same projection across all Lineage definitions.
    catalog = get_lineage_data_store().all_lineages()
    assert any(item['lineage_id'] == facade['lineage_id'] for item in catalog)


def test_first_mobile_messages_share_one_member_and_execution_settings(personal):
    ama, entry = personal
    facade = records.find_resident(entry['resident_id'])
    def route(channel):
        return family_facade.direct_member(facade, {'message_id': 'msg_' + channel, 'author_id': 'newcomer',
                                                   'origin': {'channel': {'kind': channel}}})
    with ThreadPoolExecutor(max_workers=2) as pool:
        ids = list(pool.map(route, ['weixin', 'telegram']))
    assert ids[0] == ids[1] and ids[0] != ama['resident_id']
    assert phone.ensure(facade, 'newcomer') == ids[0]
    member = records.find_resident(ids[0])
    assert member['personal_owner_id'] == 'newcomer'
    assert member['family']['role'] == 'member'
    original = resident_runtime_domain.read_resident_runtime_settings(records.find_resident(ama['resident_id']))
    copied = resident_runtime_domain.read_resident_runtime_settings(member)
    for key in ['backend', 'model', 'reasoning_effort']:
        assert copied.get(key) == original.get(key)
    from management_portal.society_service.lineage import aggregate as lineage_aggregate
    graph = lineage_aggregate.read_lineage(facade['lineage_id'], actor='newcomer')
    family = next(b['family'] for b in graph['function_blocks'] if b.get('family'))
    assert family['phone_assistant_id'] == ids[0]
    assert set(family['members']) == {ids[0], ama['resident_id']}


def test_mobile_ignores_web_solo_mute_but_keeps_quotes_and_answers(personal, monkeypatch):
    ama, entry = personal
    facade = records.find_resident(entry['resident_id'])
    rid = phone.ensure(facade, 'newcomer')
    prefs.change(facade['resident_id'], 'newcomer', ama['resident_id'], 'solo', True)
    prefs.change(facade['resident_id'], 'newcomer', rid, 'mute', True)
    message = {'message_id': 'msg_mobile', 'author_id': 'newcomer', 'origin': {'channel': {'kind': 'weixin'}}}
    from management_portal.society_service.family import chat_storage
    from management_portal.society_service.state_store import get_lineage_data_store
    with get_lineage_data_store().database.transaction() as conn:
        chat_storage.capture(conn, facade['resident_id'], 'newcomer', message['message_id'])
    assert family_facade.direct_member(facade, message) == rid
    prefs.validate_target(facade, message, rid)
    assert family_facade.direct_member(facade, {**message, 'origin': {}}) == ama['resident_id']
    monkeypatch.setattr(routing_policy, 'quoted_member', lambda *a: ama['resident_id'])
    assert family_facade.direct_member(facade, message) == ama['resident_id']
    assert family_facade.direct_member(facade, {**message, 'content_parts': [
        {'type': 'async_question_answer', 'source_message_id': 'question', 'answers': []}]}) == ama['resident_id']


def test_mobile_delivery_is_relayed_before_router_and_reply_is_projected(personal, monkeypatch):
    _, entry = personal
    facade = records.find_resident(entry['resident_id'])
    monkeypatch.setattr(resident_protocol, 'deliver_resident_input', REAL_DELIVER)
    monkeypatch.setattr(resident_intake_domain, 'deliver_resident_message_content', REAL_INTAKE)
    monkeypatch.setattr(family_quota.execution_port, 'service', lambda: Mock(accounts=lambda: {'accounts': []}))
    result = resident_protocol.deliver_resident_input({'resident_id': facade['resident_id'],
        'message': {'message_id': 'msg_' + 'c' * 32, 'content_parts': [{'type': 'text', 'text': 'hello'}]}},
        'newcomer', delivery_context=resident_protocol.ResidentDeliveryContext(channel='weixin'))
    link = family_facade.relay_links(facade)[result['message_id']]
    assert records.find_resident(link['resident_id'])['title'] == '手机助手'
    repository = resident_conversation_stream.get_repository()
    delivered = repository.message(link['resident_id'], link['message_id'])
    assert delivered['origin']['channel'] == {'kind': 'weixin'}
    assert repository.input_state(facade['resident_id'], result['message_id'])['state'] == 'completed'
    repository.append_message(link['resident_id'], {'message_id': 'msg_' + 'd' * 32, 'role': 'agent',
        'author_id': link['resident_id'], 'reply_to_message_id': link['message_id'],
        'content_parts': [{'type': 'text', 'text': 'phone answer'}]})
    repository.set_input_state(link['resident_id'], link['message_id'], 'completed')
    shown = family_facade.project_messages(facade, [repository.message(facade['resident_id'], result['message_id'])])
    assert shown[-1]['family_reply']['title'] == '手机助手'
    assert shown[-1]['family_reply']['request_channel'] == {'kind': 'weixin'}
    prefs.change(facade['resident_id'], 'newcomer', link['resident_id'], 'mute', True)
    assert prefs.filter_messages(facade, 'newcomer', shown) == shown


def test_solo_generation_changes_only_on_solo_transition(personal):
    ama, entry = personal
    fid = entry['resident_id']
    def token():
        return prefs.get(fid, 'newcomer')['solo_notice_token']
    prefs.change(fid, 'newcomer', ama['resident_id'], 'solo', True)
    first = token()
    prefs.change(fid, 'newcomer', ama['resident_id'], 'mute', True)
    assert token() == first
    prefs.change(fid, 'newcomer', ama['resident_id'], 'solo', False)
    prefs.change(fid, 'newcomer', ama['resident_id'], 'solo', True)
    assert token() != first


@pytest.mark.parametrize('source_kind', ['own_input', 'member_reply', 'history'])
def test_mobile_quotes_are_enriched_projected_and_route_to_the_source(personal, monkeypatch, source_kind):
    ama, entry = personal
    facade = records.find_resident(entry['resident_id'])
    monkeypatch.setattr(resident_protocol, 'deliver_resident_input', REAL_DELIVER)
    monkeypatch.setattr(resident_intake_domain, 'deliver_resident_message_content', REAL_INTAKE)
    monkeypatch.setattr(family_quota.execution_port, 'service', lambda: Mock(accounts=lambda: {'accounts': []}))
    repo = resident_conversation_stream.get_repository()
    first_id, reply_id = 'msg_' + 'e' * 32, 'msg_' + 'f' * 32

    def send(mid, quote=None):
        message = {'message_id': mid, 'content_parts': [{'type': 'text', 'text': 'phone request'}]}
        if quote:
            message['quote'] = {'message_id': quote}
        return resident_protocol.deliver_resident_input({'resident_id': facade['resident_id'], 'message': message},
            'newcomer', delivery_context=resident_protocol.ResidentDeliveryContext(channel='weixin'))

    send(first_id)
    link = family_facade.relay_links(facade)[first_id]
    if source_kind in {'member_reply', 'history'}:
        # Consume the admitted input into Chat before completing the simulated turn.
        admitted = repo.messages.stored_message(link['resident_id'], link['message_id'])
        assert admitted['business_ref'] == family_facade.relay_mark(facade['resident_id'], first_id)
        repo.append_message(link['resident_id'], admitted)
        repo.append_message(link['resident_id'], {'message_id': reply_id, 'role': 'agent',
            'author_id': link['resident_id'], 'reply_to_message_id': link['message_id'],
            'content_parts': [{'type': 'text', 'text': 'member reply'}]})
        repo.set_input_state(link['resident_id'], link['message_id'], 'completed')
        target, expected = reply_id, link['resident_id']
        if source_kind == 'history':
            from management_portal.features.telepus.router_core import conversation_rounds
            history = conversation_rounds(family_facade.project_messages(facade, [repo.message(facade['resident_id'], first_id)]))
            target = history[0]['reply']['message_id']
    else:
        target, expected = first_id, link['resident_id']
    next_id = 'msg_' + 'a1' * 16
    send(next_id, target)
    assert family_facade.relay_links(facade)[next_id]['resident_id'] == expected
    saved = repo.message(facade['resident_id'], next_id)
    shown = family_facade.project_messages(facade, [saved])[0]
    assert shown['quote']['message_id'] == target
    assert shown['quote']['text']
    assert shown['quote']['author_id']
