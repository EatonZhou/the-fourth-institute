"""
:module: resident.conversation
:importance: P1
"""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from tests.support.cross_owner_storage_test_support import ACTOR, owners  # noqa: F401
from tests.support.team_workflow_test_support import team  # noqa: F401
from tests.support.family_mailbox_projection_test_support import _run_group, make_grouped_family

from management_portal.society_service.conversation import read_state as reads
from management_common.state import reads as receipts
from management_portal.execution import transaction_facts
from management_portal.society_service.resident import conversation_stream as stream
from management_portal.society_service.resident import conversation_records as resident_conversation_records
from tests.support.execution_layer_test_support import bind_test_execution_owner
from tests.support.agent_conversation_index_backend_test_support import _register_protocol_resident


RESIDENT = 'resident_777777777777'
KEY = 'resident:' + RESIDENT


@pytest.fixture
def chat(tmp_path, monkeypatch, request):
    bind_test_execution_owner(tmp_path, monkeypatch, request)
    _register_protocol_resident(RESIDENT)
    for actor in ('sample_admin', 'CASE-A', 'resident_888888888888'):
        reads.delete_actor(actor)
    return stream.get_repository()


def say(chat, message_id, role='user', **fields):
    return chat.append_message(RESIDENT, {
        'message_id': message_id, 'role': role,
        'author_id': 'sample_admin' if role == 'user' else RESIDENT,
        'created_at': '2026-10-15T10:00:00Z',
        'content_parts': [{'type': 'text', 'text': 'hello'}], **fields,
    })


def unread(actor='sample_admin'):
    return reads.unread({'key': KEY}, reads.load(actor))


@pytest.mark.parametrize('outcome', ['completed', 'failed', 'cancelled'])
def test_offline_result_persists_for_sender_and_read_survives_event_replay(chat, outcome, monkeypatch):
    """Resident 用户未读布尔记录

    test_offline_result_persists_for_sender_and_read_survives_event_replay

    :design: decision_15f7df737ed5
    :design-point:
    """
    say(chat, 'request')
    assert not unread()
    if outcome == 'completed':
        say(chat, 'reply', 'agent', reply_to_message_id='request')
        assert not unread()
    lookups = []
    lookup = transaction_facts.chat_delivery

    def delivery(connection, agent_id, ids, **kwargs):
        assert connection.in_transaction and connection is chat.state_store.database._current_connection()
        lookups.append((agent_id, ids, kwargs))
        return lookup(connection, agent_id, ids, **kwargs)

    def forbidden(*args, **kwargs):
        pytest.fail("Terminal writes must not call Execution for message bodies, replies or alerts")

    with monkeypatch.context() as patch:
        patch.setattr(transaction_facts, "chat_delivery", delivery)
        for name in ("chat_final_replies_many", "chat_message_headers", "chat_message", "group_source_message"):
            patch.setattr(chat.agent_data, name, forbidden)
        chat.set_input_state(RESIDENT, 'request', outcome)
    assert lookups == [(RESIDENT, ["request"], {"settlement": True})]
    assert unread() and not unread('CASE-A')
    # A fresh process/database handle sees the same persisted flag.
    receipts._database.cache_clear()
    assert unread()
    reads.set_read('sample_admin', KEY, unread_value=False)
    assert not unread()
    chat.set_input_state(RESIDENT, 'request', outcome, updated_at='2026-10-16T10:00:00Z')
    assert not unread()


def test_a_late_outcome_orders_and_pages_the_conversation_by_its_time(chat, monkeypatch):
    """请求的结局时间参与 Mailbox 排序和分页

    用户先给一个 Resident 发请求，再和另一个 Resident 说话；前一个请求后来完成，
    它的对话按完成时间排在前面。服务端分页和条目显示用同一个时间，所以后一页的
    对话不会比已经显示的更新。只有请求结局、用户没有参与的对话不进入列表。
    结局时间在分页 SQL 里参与排序，有结局的对话不另做一次活动读取。

    :design: decision_15f7df737ed5
    """
    from management_portal.web.views import agent_conversation_index_backend as backend

    other = 'resident_999999999999'
    _register_protocol_resident(other)
    say(chat, 'request')
    chat.append_message(other, {
        'message_id': 'later', 'role': 'user', 'author_id': 'sample_admin', 'created_at': '2026-10-15T11:00:00Z',
        'content_parts': [{'type': 'text', 'text': 'hello'}],
    })
    say(chat, 'reply', 'agent', reply_to_message_id='request')
    finished = '2026-10-15T12:30:00.250000Z'
    chat.set_input_state(RESIDENT, 'request', 'completed', updated_at=finished)
    with receipts.database().transaction() as connection:
        receipts.alert(connection, ['sample_admin'], 'resident:resident_aaaaaaaaaaaa', 'elsewhere', at='2026-10-15T13:00:00Z')
    expected = [(KEY, finished), ('resident:' + other, '2026-10-15T11:00:00Z')]
    assert list(chat.actor_activity('sample_admin').items()) == [(key.removeprefix('resident:'), at) for key, at in expected]
    monkeypatch.setattr(chat.agent_data, 'chat_actor_activity',
                        lambda *args, **kwargs: pytest.fail('outcomes are paged in SQL'))
    shown, token = [], ''
    for _ in expected:
        page = backend.build_entries_page('sample_admin', page_size=1, page_token=token)
        shown += [(entry['key'], entry['updated_at']) for entry in page['entries'] if entry['key'].startswith('resident:')]
        token = page['next_page_token']
    assert shown == expected and token == ''


def test_control_receipt_does_not_notify_but_late_real_reply_does(chat, monkeypatch):
    """Resident 用户未读布尔记录

    test_control_receipt_does_not_notify_but_late_real_reply_does

    :design: decision_15f7df737ed5
    :design-point:
    """
    deliveries = []
    original = transaction_facts.chat_delivery

    def observe(connection, owner, ids, **kwargs):
        deliveries.append((owner, ids, kwargs))
        return original(connection, owner, ids, **kwargs)

    monkeypatch.setattr(transaction_facts, 'chat_delivery', observe)
    say(chat, 'request')
    say(chat, 'receipt', 'system', reply_to_message_id='request')
    assert deliveries == []  # Append already has the persisted message.
    chat.set_input_state(RESIDENT, 'request', 'completed')
    assert not unread()
    say(chat, 'answer', 'agent', reply_to_message_id='request')
    assert deliveries == [(RESIDENT, ['request'], {'settlement': True})] * 2
    assert unread()


def test_resident_caller_keeps_its_existing_mailbox_read_contract(chat):
    """Resident 用户未读布尔记录

    test_resident_caller_keeps_its_existing_mailbox_read_contract

    :design: decision_15f7df737ed5
    :design-point:
    """
    sender = 'resident_888888888888'
    say(chat, 'request-from-resident', author_id=sender)
    chat.set_input_state(RESIDENT, 'request-from-resident', 'failed')
    assert unread(sender) and not unread()


def test_addressed_message_notifies_only_recipient_and_clear_removes_flag(chat):
    """Resident 用户未读布尔记录

    test_addressed_message_notifies_only_recipient_and_clear_removes_flag

    :design: decision_15f7df737ed5
    :design-point:
    """
    message = say(chat, 'outward', 'agent', recipients=[{'kind': 'user', 'id': 'CASE-A'}])
    assert unread('CASE-A') and not unread()
    reads.set_read('CASE-A', KEY, unread_value=False)
    chat.append_message(RESIDENT, message)
    assert not unread('CASE-A')
    say(chat, 'outward-next', 'agent', recipients=[{'kind': 'user', 'id': 'CASE-A'}])
    assert unread('CASE-A')
    chat.state_store.database.write(lambda connection: chat.events.record_event(
        connection, RESIDENT, resident_conversation_records.CONTEXT_CLEARED, {'context_cleared': True},
    ))
    assert not unread('CASE-A')


def test_unread_write_rolls_back_with_conversation_event(chat):
    """Resident 用户未读布尔记录

    test_unread_write_rolls_back_with_conversation_event

    :design: decision_15f7df737ed5
    :design-point:
    """
    say(chat, 'request')
    with pytest.raises(RuntimeError):
        with chat.state_store.database.transaction() as connection:
            chat.events.record_event(connection, RESIDENT, resident_conversation_records.INPUT_STATE_CHANGED, {
                'input_state': {'message_id': 'request', 'state': 'failed',
                                'updated_at': '2026-10-15T10:00:01Z'},
            })
            raise RuntimeError('rollback')
    assert not unread()


def test_observe_sets_boolean_without_activity_or_completion_scan(chat, monkeypatch):
    """Resident 用户未读布尔记录

    test_observe_sets_boolean_without_activity_or_completion_scan

    :design: decision_15f7df737ed5
    :design-point:
    """
    from management_portal.web import serve_management_portal as portal
    from management_portal.web import web_clients, web_inbox
    from management_portal.society_service.resident import conversation_projection_domain as resident_conversation_projection_domain

    say(chat, 'request')
    chat.set_input_state(RESIDENT, 'request', 'failed')
    monkeypatch.setattr(resident_conversation_projection_domain, 'conversation_family_summaries',
                        lambda *a: pytest.fail('reading must not scan completed work'))
    web_inbox._set_agent_conversation_read_state('sample_admin', f'resident:{RESIDENT}', unread=False)
    assert not unread()


def test_mailbox_mark_read_persists_through_isa_and_state_refresh(chat, monkeypatch):
    """经 ISA 标记 Mailbox 条目已读或未读后，状态持久保存并反映到 Resident 视图

    :module: resident.identity
    :importance: P2
    """
    from types import SimpleNamespace
    from management_portal.society_service.resident import view_projection as resident_view_projection; from management_portal.web import serve_management_portal as portal, web_isa
    from management_portal.web import web_clients, web_inbox

    say(chat, 'request')
    chat.set_input_state(RESIDENT, 'request', 'failed')
    monkeypatch.setattr(web_clients.resident_api, 'resolve_resident_identity', lambda *a: {})
    revision = 0
    for value in (False, True, False):
        call = SimpleNamespace(caller='sample_admin', argument={'key': KEY, 'unread': value}.get,
                               expected_version_for=lambda key: None)
        result = web_isa.mark_inbox_item_read(call)
        assert result['item']['unread'] is value
        assert unread() is value
        projected = resident_view_projection.attach_viewer_state([{'resident_id': RESIDENT}], 'sample_admin')
        assert projected[0]['viewer_state']['unread'] is value
        # Every change carries a newer revision, in the result and in the Resident state alike.
        assert projected[0]['viewer_state']['read_revision'] == result['item']['read_revision'] > revision
        revision = result['item']['read_revision']


def test_marking_read_with_a_seen_revision_keeps_a_newer_alert_unread(chat, monkeypatch):
    """看过的修订号落后时标为已读被拒绝，新提醒保持未读

    浏览器或客户端按看到的修订号标为已读；这之后到达的新回复推进了提醒和修订号，
    修改被拒绝并给出当前修订号，新回复保持未读；用当前修订号再标即可成功。

    :design: decision_15f7df737ed5
    """
    from types import SimpleNamespace
    from management_portal.web import serve_management_portal as portal, web_isa
    from management_portal.web import web_clients, web_inbox
    from management_portal.hatg.contracts import InstructionError

    say(chat, 'outward', 'agent', recipients=[{'kind': 'user', 'id': 'sample_admin'}])
    seen = reads.row(reads.load('sample_admin'), KEY)['read_revision']
    say(chat, 'outward-next', 'agent', recipients=[{'kind': 'user', 'id': 'sample_admin'}])
    monkeypatch.setattr(web_clients.resident_api, 'resolve_resident_identity', lambda *a: {})

    def mark(expected):
        return web_isa.mark_inbox_item_read(SimpleNamespace(
            caller='sample_admin', argument={'key': KEY, 'unread': False}.get,
            expected_version_for=lambda key: expected,
        ))

    with pytest.raises(InstructionError) as refused:
        mark(str(seen))
    assert refused.value.code == 'instruction.version_conflict'
    assert unread()
    current = reads.row(reads.load('sample_admin'), KEY)['read_revision']
    assert refused.value.details['current_version'] == str(current)
    assert mark(str(current))['item']['unread'] is False
    assert not unread()


def test_notifiable_probe_widens_past_control_receipts_and_preserves_late_completion(chat):
    ids = [f"older-request-{i}" for i in range(20)]
    for i, mid in enumerate(ids):
        say(chat, mid)
        chat.set_input_state(RESIDENT, mid, "completed", updated_at=f"2026-10-20T10:00:{i:02d}Z")
    say(chat, "early-reply", "agent", reply_to_message_id=ids[1])
    assert chat.latest_notifiable_input_states_for_messages({RESIDENT: ids})[RESIDENT]["message_id"] == ids[1]
    say(chat, "recent-reply", "agent", reply_to_message_id=ids[-1])
    say(chat, "late-reply", "agent", reply_to_message_id=ids[0])
    chat.set_input_state(RESIDENT, ids[0], "completed", updated_at="2026-10-21T10:00:00Z")
    from management_portal.society_service.resident.conversation_projection_domain import conversation_family_summaries
    summary = conversation_family_summaries([RESIDENT], "sample_admin")[RESIDENT]
    assert summary["unread_signature"]["input_message_id"] == ids[0]
    assert chat.latest_notifiable_input_states_for_messages({RESIDENT: ids})[RESIDENT]["message_id"] == ids[0]


def test_notifiable_fallback_releases_snapshot_and_rechecks_all_requested_inputs(chat, monkeypatch):
    ids = [f"outcome-{i}" for i in range(14)]
    for i, mid in enumerate(ids):
        say(chat, mid)
        chat.set_input_state(RESIDENT, mid, "completed", updated_at=f"2026-10-20T10:00:{i:02d}Z")
    say(chat, "early-reply", "agent", reply_to_message_id=ids[1])
    db = chat.state_store.database
    calls = []
    probe = chat.inputs._latest_notifiable

    def check(values, **kwargs):
        assert db._current_connection() is None
        calls.append([value["message_id"] for value in values[RESIDENT]])
        result = probe(values, **kwargs)
        if not result and len(calls) == 1:
            # While Execution checks answers, the newest input can itself
            # gain an answer. The wider read must consider that input again.
            say(chat, "late-reply", "agent", reply_to_message_id=ids[-1])
        return result

    monkeypatch.setattr(chat.inputs, "_latest_notifiable", check)
    result = chat.latest_notifiable_input_states_for_messages({RESIDENT: ids})
    assert result[RESIDENT]["reply_message_ids"] == ["late-reply"]
    assert len(calls) == 2 and len(calls[0]) < len(ids) and set(calls[1]) == set(ids)


def test_nested_group_uses_one_selection_and_atomic_alerts(team, monkeypatch):
    case = make_grouped_family(team, nested=True)
    reply = _run_group(case)
    rid, group, repo = case.member_id, case.group_id, case.repository
    database = repo.state_store.database
    key = 'resident:' + case.facade_id
    reads.set_read(ACTOR, key, unread_value=False)
    before = repo.current_projection(rid)['cursor']
    selections = []
    original = transaction_facts.chat_delivery

    def observe(connection, owner, ids, **kwargs):
        assert connection is database._current_connection() and connection.in_transaction
        if kwargs.get('settlement'):
            selections.append((owner, set(ids)))
        return original(connection, owner, ids, **kwargs)

    def forbidden(*args, **kwargs):
        pytest.fail("No AgentData RPC inside grouped settlement or its nested replay")

    with monkeypatch.context() as patch:
        patch.setattr(transaction_facts, 'chat_delivery', observe)
        for name in ('chat_message', 'group_source_message', 'chat_final_replies_many',
                     'chat_message_headers', 'input_work_states', 'trace_chat_messages_many'):
            patch.setattr(repo.agent_data, name, forbidden)
        with pytest.raises(RuntimeError, match='undo group'):
            with database.transaction():
                result = repo.set_input_state(rid, group, 'failed')
                assert result['reply_message_ids'] == [reply['message_id']]
                assert repo.input_status(rid, case.originals[0])['state'] == 'failed'
                raise RuntimeError('undo group')
        assert not reads.unread({'key': key}, reads.load(ACTOR))
        assert repo.current_projection(rid)['cursor'] == before
        assert repo.input_status(rid, group)['state'] == 'running'
        with database.transaction():
            result = repo.set_input_state(rid, group, 'failed')
            assert repo.set_input_state(rid, group, 'completed') == result
        assert selections == [(rid, {group, *case.originals})] * 2
    assert reads.unread({'key': key}, reads.load(ACTOR))
    events = repo.events_after(rid, before)['events']
    states = [e['payload']['input_state'] for e in events if e['event_type'] == resident_conversation_records.INPUT_STATE_CHANGED]
    assert [s['state'] for s in states] == ['failed'] * 3
    assert states[0]['message_id'] == group
    assert {s['message_id'] for s in states[1:]} == set(case.originals)
    assert all(s['reply_message_ids'] == [reply['message_id']] for s in states)


def test_late_reply_racing_completion_alerts_once_and_survives_replay(chat):
    say(chat, 'racing')
    before = chat.current_projection(RESIDENT)['cursor']
    ready = Barrier(2)

    def reply():
        ready.wait(timeout=10)
        return say(chat, 'answer', 'agent', reply_to_message_id='racing')

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(reply)
        ready.wait(timeout=10)
        chat.set_input_state(RESIDENT, 'racing', 'completed')
        answer = pending.result(timeout=20)
    assert unread()
    reads.set_read('sample_admin', KEY, unread_value=False)
    chat.append_message(RESIDENT, answer)
    assert chat.set_input_state(RESIDENT, 'racing', 'failed')['reply_message_ids'] == ['answer']
    assert not unread()
    events = chat.events_after(RESIDENT, before)['events']
    assert [e['cursor'] for e in events] == list(range(before + 1, before + 1 + len(events)))
    assert [e['payload']['input_state']['state'] for e in events
            if e['event_type'] == resident_conversation_records.INPUT_STATE_CHANGED] == ['completed']


def test_terminal_reads_waiting_sender_and_rejects_unverified_relay(chat):
    chat.accept_user_message(RESIDENT, {
        'message_id': 'waiting', 'role': 'user', 'author_id': 'CASE-A',
        'created_at': '2026-10-15T10:00:00Z', 'content_parts': [{'type': 'text', 'text': 'pending'}],
    })
    chat.set_input_state(RESIDENT, 'waiting', 'cancelled')
    assert unread('CASE-A') and not unread()
    assert not chat.waiting(RESIDENT, 'waiting')
    other = 'resident_999999999999'
    _register_protocol_resident(other)
    original = 'msg_' + 'a' * 32
    chat.append_message(other, {
        'message_id': original, 'role': 'user', 'author_id': 'sample_admin',
        'created_at': '2026-10-15T10:01:00Z', 'content_parts': [{'type': 'text', 'text': 'original'}],
    })
    say(chat, 'copy', business_ref=f'{other}/message/{original}')
    chat.set_input_state(RESIDENT, 'copy', 'failed')
    assert not unread()
    assert not reads.unread({'key': 'resident:' + other}, reads.load('sample_admin'))


def test_outcome_order_uses_instants_within_the_same_second(chat):
    """同秒内稍晚的结果在状态列表和未读汇总中都排在前面。"""
    for mid, stamp in (("z", "2026-10-20T10:00:00Z"), ("a", "2026-10-20T10:00:00.001Z")):
        say(chat, mid)
        chat.set_input_state(RESIDENT, mid, "failed", updated_at=stamp)
    assert [item["message_id"] for item in chat.input_statuses(RESIDENT)] == ["a", "z"]
    assert chat.latest_notifiable_input_states_for_messages({RESIDENT: ["z", "a"]})[RESIDENT]["message_id"] == "a"
