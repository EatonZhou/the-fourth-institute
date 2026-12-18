"""Family relays follow real Mailbox groups while preserving source identities.

:module: workflow.project
"""
from tests.support import society_publication_test_support as pub

from tests.support.team_workflow_test_support import team  # noqa: F401 - fixture dependencies
from tests.support.family_mailbox_projection_test_support import _messages, _run_group, grouped_family, make_grouped_family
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
    from management_portal.society_service.resident import execution_work, finalization_retry

    record = resident_record_domain.find_resident(case.member_id)
    job = {**execution_work.read(record), **execution_work.continuation_fields(record)}
    execution_work.write(record, job)
    monkeypatch.setattr(finalization_retry, "MAX_IDENTICAL_FAILURES", 1)
    finalization_retry.record_failure(case.member_id, job, ValueError("commit failed"), "cancelled")
    pub.drain(case.member_id)
    relay = next(item["relay"] for item in _messages(case) if item.get("relay"))
    assert relay["work_state"] == "finalization_failed"
    assert relay["error"] == "ValueError: commit failed"
    runtime = family_facade._project_runtime(case.facade, {"state": {}}, {})
    assert runtime["state"]["work_state"] == "finalization_failed"
    assert runtime["state"]["error"] == "ValueError: commit failed"


@pytest.mark.parametrize("nested", [False, True], ids=["direct", "nested"])
def test_running_group_projects_relay_reply_progress_and_runtime(team, nested):
    """真实合并输入运行后，原请求保留原成员 ID，并显示组的回复和执行进度。"""
    case = make_grouped_family(team, nested)
    inner_id = team.source["resident_id"] if nested else None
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
    lookup = family_facade.projected_reply(case.facade, reply["message_id"])
    assert lookup["family_reply"]["request_message_id"] == second["message_id"]
    assert family_facade.relay_activity(case.facade_id)["message_id"] == second["message_id"]
    # The group's later cancellation has the same status as the independent
    # withdrawal. Status/reply equality must not manufacture a shared receipt.
    case.repository.set_input_state(case.member_id, case.group_id, "cancelled")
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
    data = case.repository.state_store.mailboxes
    original_groups = data.input_groups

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
    monkeypatch.setattr(data, "input_groups", groups)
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
        body = json.dumps({'schema': 'tfi.hatg-instruction', 'instruction': name, 'arguments': args}).encode()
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


def test_reverse_lookup_shares_group_and_nested_chain_across_selected_replies(team, monkeypatch):
    """Both facades resolve multiple outputs of one group using one membership check."""
    from management_portal.society_service.family import reply_lookup
    from management_common.postgres.database import PostgresConnection

    case = make_grouped_family(team, nested=True)
    first = _run_group(case)
    repo = case.repository
    inner = resident_record_domain.find_resident(team.source["resident_id"])
    facades = {case.facade_id: case.facade, inner["resident_id"]: inner}
    ids = [first["message_id"]]
    for _ in range(11):
        ids.append("msg_" + uuid.uuid4().hex)
        repo.append_message(case.member_id, {**first, "message_id": ids[-1]})

    queries, group_reads, bodies, decoded = [], [], [], []
    execute = PostgresConnection.execute
    groups = repo.state_store.mailboxes.input_groups_many
    read = repo.messages.stored_messages_many
    decode = reply_lookup.message_from_storage

    def counted(connection, sql, *args, **kwargs):
        queries.append(sql)
        return execute(connection, sql, *args, **kwargs)

    def selected(keys):
        bodies.append(list(keys))
        return read(bodies[-1])

    def grouped(keys):
        group_reads.append(list(keys))
        return groups(group_reads[-1])

    def public(message):
        decoded.append(message["message_id"])
        return decode(message)

    monkeypatch.setattr(PostgresConnection, "execute", counted)
    monkeypatch.setattr(repo.state_store.mailboxes, "input_groups_many", grouped)
    monkeypatch.setattr(repo.messages, "stored_messages_many", selected)
    monkeypatch.setattr(reply_lookup, "message_from_storage", public)
    results = family_facade.relayed_replies_many(facades, dict.fromkeys(facades, ids))
    print(f"nested replies={len(ids)} facades=2 sql={len(queries)} group_reads={len(group_reads)} "
          f"body_batches={len(bodies)} decoded={len(decoded)}")
    assert set(results) == {(owner, mid) for owner in facades for mid in ids}
    for (owner, mid), result in results.items():
        assert result["reply"]["message_id"] == mid
        assert result["worker_id"] == case.member_id
        if owner == case.facade_id:
            assert result["request_message_id"] == case.requests[0]["message_id"]
            assert result["via"] == [inner["resident_id"]]
        else:
            assert result["via"] == []
    assert group_reads == [[(case.member_id, mid) for mid in case.originals]]
    assert len(bodies) <= 4
    assert len(decoded) == len(set(decoded))
    assert len(queries) < 100


def test_snapshot_shares_page_holders_with_runtime(team, monkeypatch):
    """Read the projected rows once. Off-page active requests still control the header."""
    case = make_grouped_family(team, nested=True)
    reply = _run_group(case)
    repo = case.repository
    reads, hops = [], []
    get_groups = repo.state_store.mailboxes.input_groups_many
    get_links = repo.state_store.family_relays.links_for

    def groups(keys):
        reads.append(list(keys))
        return get_groups(reads[-1])

    def links(requests, **kwargs):
        hops.append(requests)
        return get_links(requests, **kwargs)

    monkeypatch.setattr(repo.state_store.mailboxes, "input_groups_many", groups)
    monkeypatch.setattr(repo.state_store.family_relays, "links_for", links)
    ids = [m["message_id"] for m in case.requests]
    snapshot = family_facade.project_snapshot(case.facade, {
        "state": {}, "messages": deepcopy(case.requests),
        "input_states": [{"message_id": mid, "state": "completed"} for mid in ids],
    })
    shown = [m for m in snapshot["messages"] if m["message_id"] == reply["message_id"]]
    assert len(shown) == 1
    assert shown[0]["family_reply"]["request_message_ids"] == ids
    assert snapshot["state"]["active_message_id"] in ids
    print(f"nested page group_reads={len(reads)} nested_links={len(hops)}")
    assert len(hops) == len(reads) == 1
    assert set(reads[0]) == {(case.member_id, mid) for mid in case.originals}

    # A history window containing no inputs must not suppress ongoing work.
    empty = family_facade.project_snapshot(case.facade, {"state": {}, "messages": [], "input_states": []})
    assert empty["state"]["active_message_id"] in ids
    assert empty["messages"] == []


def test_unrouted_page_reads_frozen_policy_without_reloading_each_request(grouped_family, monkeypatch):
    """Unquoted external requests need no body lookup to rule out incoming relays."""
    from management_common.postgres.database import PostgresConnection

    case = grouped_family
    repo = case.repository
    requests = [{**case.requests[0], "message_id": "msg_" + uuid.uuid4().hex} for _ in range(12)]
    states = {request["message_id"]: "queued" for request in requests}
    for request in requests:
        repo.append_message(case.facade_id, request)
    reads = []
    queries = []
    execute = PostgresConnection.execute
    get_ref = repo.message_business_ref

    def count_ref(rid, mid):
        reads.append(mid)
        return get_ref(rid, mid)

    def count_query(connection, sql, *args, **kwargs):
        queries.append(sql)
        return execute(connection, sql, *args, **kwargs)

    monkeypatch.setattr(repo, "message_business_ref", count_ref)
    monkeypatch.setattr(PostgresConnection, "execute", count_query)
    shown = family_facade.project_messages(case.facade, requests, input_states=states)
    assert [item["message_id"] for item in shown] == list(states)
    assert all(item["relay"]["state"] == "routing" for item in shown)
    print(f"unrouted requests={len(states)} sql={len(queries)} refs={len(reads)}")
    assert not reads
    assert len(queries) < 20


def test_recovery_messages_batch_distinct_originals_and_keep_cancellations(grouped_family, monkeypatch):
    """Two continued requests may have repeated controls, including a withdrawn one."""
    case = grouped_family
    repo = case.repository
    links = repo.state_store.family_relays
    commands = [{**case.requests[0], "message_id": "msg_" + uuid.uuid4().hex} for _ in range(12)]
    originals = [request["message_id"] for request in case.requests]
    with links.transaction(case.facade["lineage_id"], case.facade_id) as ledger:
        ledger["recoveries"] = {message["message_id"]: {
            "request_message_id": originals[i % 2], "status": "observing",
        } for i, message in enumerate(commands)}
    repo.set_input_state(case.facade_id, commands[-1]["message_id"], "cancelled")
    calls = []
    read = repo.input_states_by_id

    def states(keys):
        calls.append(list(keys))
        return read(calls[-1])

    monkeypatch.setattr(repo, "input_states_by_id", states)
    shown = family_facade.project_messages(case.facade, commands)
    assert all(item["relay"]["state"] == "recovery" for item in shown[:-1])
    assert [item["relay"]["original_message_id"] for item in shown[:-1]] == (originals * 6)[:-1]
    assert shown[-1]["withdrawn"] and not shown[-1]["content_parts"]
    print(f"recovery commands={len(commands)} state_batches={len(calls)}")
    assert len(calls) == 1
    assert set(calls[0]) == {(case.member_id, mid) for mid in case.originals}


def test_exact_reply_only_needs_original_for_personal_channel(grouped_family, monkeypatch):
    case = grouped_family
    reply = _run_group(case)
    repo = case.repository
    reads = []
    original = repo.message

    def read(owner, identity):
        reads.append((owner, identity))
        message = original(owner, identity)
        return {**message, "origin": {"channel": {"kind": "weixin"}}}

    monkeypatch.setattr(repo, "message", read)
    standard = family_facade.projected_reply(case.facade, reply["message_id"])
    assert not reads
    assert "request_channel" not in standard["family_reply"]
    personal = {**case.facade, "family": {**case.facade["family"], "personal_ama_id": case.member_id}}
    mobile = family_facade.projected_reply(personal, reply["message_id"])
    assert mobile["family_reply"]["request_channel"] == {"kind": "weixin"}
    assert reads == [(case.facade_id, standard["family_reply"]["request_message_id"])]
