"""Family relays follow real Mailbox groups while preserving source identities.

:module: workflow.project
"""

from tests.support.team_workflow_test_support import team  # noqa: F401 - fixture dependencies
from tests.support.family_mailbox_projection_test_support import _messages, _nest, _run_group, grouped_family
from copy import deepcopy
import uuid

import pytest

from management_portal.society_service.family import facade as family_facade; from management_portal.society_service.resident import mailbox as resident_mailbox, record_domain as resident_record_domain
from management_portal.society_service.resident import conversation_records as resident_conversation_records
from tests.support.cross_owner_storage_test_support import owners
from tests.support.team_workflow_test_support import instruction










def test_finalization_error_follows_active_member_into_facade(grouped_family, monkeypatch):
    case = grouped_family
    _run_group(case)
    from management_portal.society_service.resident import delivery_work, execution_work, finalization_retry

    record = resident_record_domain.find_resident(case.member_id)
    job = {**execution_work.read(record), **execution_work.continuation_fields(record)}
    execution_work.write(record, job)
    monkeypatch.setattr(finalization_retry, "MAX_IDENTICAL_FAILURES", 1)
    finalization_retry.record_failure(case.member_id, job, ValueError("commit failed"), "cancelled")
    delivery_work.drain(case.member_id)
    relay = next(item["relay"] for item in _messages(case) if item.get("relay"))
    assert relay["work_state"] == "finalization_failed"
    assert relay["error"] == "ValueError: commit failed"
    runtime = family_facade._project_runtime(case.facade, {"state": {}}, {})
    assert runtime["state"]["work_state"] == "finalization_failed"
    assert runtime["state"]["error"] == "ValueError: commit failed"


@pytest.mark.parametrize("nested", [False, True], ids=["direct", "nested"])
def test_running_group_projects_relay_reply_progress_and_runtime(grouped_family, nested, monkeypatch):
    """真实合并输入运行后，原请求保留原成员 ID，并显示组的回复和执行进度。"""
    case = grouped_family
    inner_id = _nest(case) if nested else None
    reply = _run_group(case)
    messages = _messages(case)
    request = next(item for item in messages if item["message_id"] == case.requests[0]["message_id"])
    relay = request["relay"]
    assert relay["state"] == "running"
    assert relay["message_id"] == case.originals[0]
    assert relay["grouped_into_message_id"] == case.group_id
    assert relay["work_state"] == "running"
    assert relay["work_phase"] == "starting_session"
    if inner_id:
        assert [item["resident_id"] for item in relay["via"]] == [inner_id]
    replies = [item for item in messages if item["message_id"] == reply["message_id"]]
    assert len(replies) == 1
    request_ids = [item["message_id"] for item in case.requests]
    assert replies[0]["family_reply"]["request_message_ids"] == request_ids
    assert [item["message_id"] for item in messages] == [request_ids[0], reply["message_id"], request_ids[1]]
    stored = case.repository.message(case.member_id, reply["message_id"])
    assert stored["author_id"] == case.member_id
    assert stored["reply_to_message_id"] == case.group_id
    assert "family_reply" not in stored
    runtime = family_facade._project_runtime(case.facade, {"state": {"work_state": "idle"}}, {})
    assert runtime["state"]["work_state"] == "running"
    assert runtime["state"]["active_message_id"] in {item["message_id"] for item in case.requests}
    activity = family_facade.relay_activity(case.facade_id)
    assert activity["active"] is True
    assert activity["member_resident_id"] == case.member_id
    # The by-ID lookup uses the same shared reply as the conversation page.
    looked_up = family_facade.projected_reply(case.facade, reply["message_id"])
    assert looked_up["message_id"] == reply["message_id"]
    assert looked_up["author_id"] == case.facade_id
    assert looked_up["reply_to_message_id"] in {item["message_id"] for item in case.requests}

    # complete_relay is called below intake in this storage fixture. Supply
    # intake's immutable forward marks at the metadata boundary. Group
    # membership and reverse-link validation still read the real PG owners.
    links = family_facade.relay_links(case.facade)
    marks = []
    for request, original_id in zip(case.requests, case.originals):
        request_id = request["message_id"]
        if inner_id:
            inner_message = links[request_id]["message_id"]
            marks.append((inner_id, inner_message, family_facade.relay_mark(case.facade_id, request_id)))
            source = (inner_id, inner_message)
        else:
            source = (case.facade_id, request_id)
        marks.append((case.member_id, original_id, family_facade.relay_mark(*source)))
    metadata = {(resident_id, message_id): business_ref for resident_id, message_id, business_ref in marks}
    repository_type = type(case.repository)
    original_business_ref = repository_type.message_business_ref

    def business_ref(self, resident_id, message_id):
        if (resident_id, message_id) in metadata:
            return metadata[(resident_id, message_id)]
        return original_business_ref(self, resident_id, message_id)

    monkeypatch.setattr(repository_type, "message_business_ref", business_ref)
    for resident_id, message_id in metadata:
        family_facade._UNMARKED.pop((resident_id, message_id), None)
    targets = family_facade.projection_targets({
        "resident_id": case.member_id,
        "event_type": resident_conversation_records.MESSAGE_APPENDED,
        "payload": {"message": reply},
    })
    assert set(targets) == ({case.facade_id, inner_id} if inner_id else {case.facade_id})
    state_targets = family_facade.projection_targets({
        "resident_id": case.member_id,
        "event_type": resident_conversation_records.INPUT_STATE_CHANGED,
        "payload": {"input_state": {"message_id": case.group_id, "state": "running"}},
    })
    assert set(state_targets) == set(targets)


def test_shared_reply_pages_keep_identity_and_distinct_equal_text(grouped_family):
    case = grouped_family
    first = _run_group(case)
    second = {**deepcopy(first), "message_id": "msg_" + uuid.uuid4().hex}
    case.repository.append_message(case.member_id, second)
    replies = [item for item in _messages(case) if item.get("family_reply")]
    assert [item["message_id"] for item in replies] == [first["message_id"], second["message_id"]]
    assert replies[0]["content_parts"] == replies[1]["content_parts"]
    for request in case.requests:
        page = family_facade.project_messages(case.facade, [deepcopy(request)])
        page_replies = [item for item in page if item.get("family_reply")]
        assert [item["message_id"] for item in page_replies] == [first["message_id"], second["message_id"]]
        assert all(item["family_reply"]["request_message_ids"] == [request["message_id"]]
                   for item in page_replies)
        assert [item["family_position"] for item in page_replies] == [item["family_position"] for item in replies]


def test_queued_group_reports_group_queue_position(grouped_family):
    case = grouped_family
    case.repository.set_state(case.member_id, {"work_state": "running", "active_message_id": case.head})
    for message in _messages(case):
        if message["role"] == "user":
            relay = message["relay"]
            assert relay["state"] == "queued"
            assert relay["message_id"] in case.originals
            assert relay["grouped_into_message_id"] == case.group_id
            assert relay["ahead"] == 1
    assert family_facade.relay_activity(case.facade_id) == {"active": False}
    runtime = family_facade._project_runtime(case.facade, {"state": {}}, {})
    assert runtime["state"]["work_state"] == "queued"


@pytest.mark.parametrize("terminal", ["completed", "failed", "cancelled"])
def test_group_terminal_projects_before_and_after_member_receipts(grouped_family, terminal):
    """组终态到达和成员落盘两个阶段均保留原身份及共享回复。"""
    case = grouped_family
    reply = _run_group(case)
    case.repository.set_input_state(case.member_id, case.group_id, terminal)
    case.repository.set_state(case.member_id, {"work_state": "idle"})
    for durable in (False, True):
        if durable:
            record = resident_record_domain.find_resident(case.member_id)
            resident_mailbox.finish_group(record, case.group_id, terminal)
        messages = _messages(case)
        for request, original_id in zip(case.requests, case.originals):
            projected = next(item for item in messages if item["message_id"] == request["message_id"])
            assert projected["relay"]["state"] == terminal
            assert projected["relay"]["message_id"] == original_id
            assert any(request["message_id"] in (item.get("family_reply") or {}).get("request_message_ids", [])
                       and item["message_id"] == reply["message_id"] for item in messages)
        assert family_facade.relay_activity(case.facade_id) == {"active": False}
        assert family_facade._project_runtime(case.facade, {"state": {}}, {}) == {}


def test_independently_cancelled_member_does_not_inherit_running_group(grouped_family):
    case = grouped_family
    # The original has an independent withdrawal fact; the sibling still runs.
    reply = _run_group(case)
    case.repository.set_input_state(case.member_id, case.originals[0], "cancelled")
    messages = _messages(case)
    first, second = [item for item in messages if item["role"] == "user"]
    assert first["relay"]["state"] == "cancelled"
    assert first["relay"]["message_id"] == case.originals[0]
    assert "work_state" not in first["relay"]
    assert not any(item.get("message_id") == reply["message_id"]
                   and item.get("reply_to_message_id") == first["message_id"] for item in messages)
    assert second["relay"]["state"] == "running"
    assert family_facade.relay_activity(case.facade_id)["message_id"] == second["message_id"]
    # The group's later cancellation has the same status as the independent
    # withdrawal. Status/reply equality must not manufacture a shared receipt.
    case.repository.set_input_state(case.member_id, case.group_id, "cancelled")
    for durable in (False, True):
        if durable:
            resident_mailbox.finish_group(
                resident_record_domain.find_resident(case.member_id), case.group_id, "cancelled",
            )
        terminal_messages = _messages(case)
        assert not any(item.get("message_id") == reply["message_id"]
                       and item.get("reply_to_message_id") == first["message_id"] for item in terminal_messages)
        assert any(item.get("message_id") == reply["message_id"]
                   and item.get("reply_to_message_id") == second["message_id"] for item in terminal_messages)
        assert all(item["relay"]["state"] == "cancelled"
                   for item in terminal_messages if item["role"] == "user")
    assert family_facade.relay_activity(case.facade_id) == {"active": False}
    assert family_facade._project_runtime(case.facade, {"state": {}}, {}) == {}


def test_split_group_restores_original_queue_positions(grouped_family):
    case = grouped_family
    split = instruction(case.team, "SplitMailboxItem", {
        "resident_id": case.member_id, "message_id": case.group_id,
    })
    assert split.status == "committed"
    assert case.repository.input_state(case.member_id, case.group_id)["error"]["code"] == "mailbox_split"
    case.repository.set_state(case.member_id, {"work_state": "running", "active_message_id": case.head})
    for position, message in enumerate(_messages(case), start=1):
        relay = message["relay"]
        assert relay["state"] == "queued"
        assert relay["message_id"] == case.originals[position - 1]
        assert not relay.get("grouped_into_message_id")
        assert relay["ahead"] == position
    assert family_facade.relay_activity(case.facade_id) == {"active": False}


def test_multiple_relay_requests_batch_group_and_reply_reads(grouped_family, monkeypatch):
    """同一页的两个原请求共用组，读取真实存储时仅批量读取一次。"""
    case = grouped_family
    _run_group(case)
    calls = {"rounds": [], "states": [], "groups": []}
    repository_type = type(case.repository)
    inputs_type = type(case.repository.inputs)
    original_rounds = repository_type.reply_blocks
    original_states = inputs_type.input_states_by_id
    data = case.repository.agent_data
    original_groups = data.message_groups

    def rounds(self, requests, **kwargs):
        requests = list(requests)
        calls["rounds"].append(requests)
        return original_rounds(self, requests, **kwargs)

    def states(self, requests):
        requests = list(requests)
        calls["states"].append(requests)
        return original_states(self, requests)

    def groups(resident_id, message_ids):
        message_ids = list(message_ids)
        calls["groups"].append((resident_id, message_ids))
        return original_groups(resident_id, message_ids)

    monkeypatch.setattr(repository_type, "reply_blocks", rounds)
    monkeypatch.setattr(inputs_type, "input_states_by_id", states)
    monkeypatch.setattr(data, "message_groups", groups)
    projected = _messages(case)
    assert all(item["relay"]["state"] == "running" for item in projected if item["role"] == "user")
    expected = {(case.member_id, message_id) for message_id in (*case.originals, case.group_id)}
    assert len(calls["rounds"]) == len(calls["states"]) == len(calls["groups"]) == 1
    assert set(calls["rounds"][0]) == set(calls["states"][0]) == expected
    assert len(calls["rounds"][0]) == len(expected)
    assert calls["groups"][0][0] == case.member_id
    assert set(calls["groups"][0][1]) == set(case.originals)


def test_page_search_finds_replayed_member_reply_in_facade_history(grouped_family, monkeypatch, record_property):
    """The page searches the visible Family conversation, including shared member replies."""
    import asyncio
    import json
    from types import SimpleNamespace
    from starlette.requests import Request
    from management_portal.web import asgi
    from management_portal.society_service.family import chat_preferences
    from tests.support.cross_owner_storage_test_support import ACTOR

    case = grouped_family
    request = case.requests[0]
    title, detail = '青藤回访答复', '写明现状'
    request = {**request, 'content_parts': [{'type': 'text', 'text': f'首行写“{title}”'}]}
    case.repository.update_message(case.facade_id, request['message_id'], message=request)
    progress = _run_group(case)
    reply = {**progress, 'message_id': 'msg_4f112876eceb3d449538a8d5834a7550',
             'created_at': '2026-10-26T00:02:00Z',
             'content_parts': [{'type': 'text', 'text': title}, {'type': 'text', 'text': detail}]}
    for _ in range(2):
        case.repository.append_message(case.member_id, reply)
    # A member's other turns do not belong to the facade's visible conversation.
    unrelated = {**reply, 'message_id': 'msg_' + uuid.uuid4().hex, 'reply_to_message_id': case.head}
    case.repository.append_message(case.member_id, unrelated)
    monkeypatch.setattr(asgi, '_instruction_principal', lambda _: (ACTOR, 'web'))
    monkeypatch.setattr(asgi, '_same_origin', lambda _: True)

    def execute(name, args):
        body = json.dumps({'schema': 'tfi.hatg-instruction.v2', 'instruction': name, 'arguments': args}).encode()
        async def receive():
            return {'type': 'http.request', 'body': body, 'more_body': False}
        scope = {'type': 'http', 'method': 'POST', 'path': '/api/instructions/execute',
                 'headers': [], 'query_string': b'', 'app': SimpleNamespace(state=SimpleNamespace())}
        response = asyncio.run(asgi.instruction_execute(Request(scope, receive)))
        assert response.status_code == 200, response.body
        return json.loads(response.body)['result']

    def search(query, **paging):
        return execute('SearchResidentMessages', {'resident_ids': [case.facade_id], 'query': query,
                                                   'limit': 50, **paging})

    snapshot = execute('GetConversation', {'resident_id': case.facade_id})
    displayed = snapshot['messages']
    index = next(i for i, msg in enumerate(displayed) if msg['message_id'] == reply['message_id'])
    shared = search(title)
    only_reply = search(detail)
    hits = [hit['message']['message_id'] for hit in shared['results']]
    detail_hits = [hit['message']['message_id'] for hit in only_reply['results']]
    record_property('page_search', json.dumps({'http': 200, 'facade': case.facade_id,
                    'input': request['message_id'], 'reply': reply['message_id'], title: hits,
                    detail: detail_hits}, ensure_ascii=False))
    assert hits == [reply['message_id'], request['message_id']]
    assert detail_hits == [reply['message_id']]
    hit = only_reply['results'][0]
    assert hit['resident_id'] == case.facade_id
    assert hit['message'] == displayed[index]
    assert hit['previous_message_id'] == displayed[index - 1]['message_id']
    assert hit['next_message_id'] == displayed[index + 1]['message_id']
    assert search('group progress')['results'][0]['message']['message_id'] == progress['message_id']
    page = search(title, limit=1)
    assert page['results'] == shared['results'][:1]
    assert search(title, limit=1, cursor=page['next_cursor'])['results'] == shared['results'][1:]
    chat_preferences.change(case.facade_id, ACTOR, case.member_id, 'mute', True)
    assert search(title)['results'] == []
