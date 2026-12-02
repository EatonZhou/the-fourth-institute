"""Display ownership follows confirmed delivery; execution outcomes stay intact.

:module: platform.core
"""
from management_portal.execution.agent_data.data_store import get_agent_data_store
from management_portal.society_service.family import facade as family_facade
from tests.support.conversation_input_work_test_support import delivered_work, team, owners  # noqa: F401


def test_confirmed_injection_owns_following_output_across_reads(delivered_work):
    rid, repo, store, head, appended, execution, _ = delivered_work
    message = {"message_id": "msg_following", "role": "agent", "author_id": rid,
               "reply_to_message_id": head, "execution_id": execution,
               "content_parts": [{"type": "text", "text": "Answer the supplied correction"}]}
    repo.append_message(rid, message)
    public = repo.message(rid, message["message_id"])
    assert public["reply_to_message_id"] == head
    assert public["display_reply_to_message_id"] == appended
    blocks = repo.reply_blocks([(rid, head), (rid, appended)])
    assert not blocks[(rid, head)]["replies"]
    assert [r["message_id"] for r in blocks[(rid, appended)]["replies"]] == [message["message_id"]]
    assert repo.reply_rounds([(rid, head)])[(rid, head)]["replies"][0]["message_id"] == message["message_id"]
    # An independently read page does not need the primary request loaded.
    assert repo.reply_blocks([(rid, appended)])[(rid, appended)]["replies"] == blocks[(rid, appended)]["replies"]


def test_unconfirmed_mailbox_input_cannot_steal_reply(delivered_work):
    rid, repo, store, head, appended, execution, _ = delivered_work
    queued = {"message_id": "msg_still_queued", "role": "user", "author_id": "CASE-A",
              "content_parts": [{"type": "text", "text": "not delivered"}]}
    repo.accept_user_message(rid, queued)
    reply = {"message_id": "msg_after_queue", "role": "agent", "author_id": rid,
             "reply_to_message_id": head, "execution_id": execution,
             "content_parts": [{"type": "text", "text": "still answers the delivered input"}]}
    repo.append_message(rid, reply)
    assert repo.message(rid, reply["message_id"])["display_reply_to_message_id"] == appended


def test_finished_subagent_card_stays_with_the_latest_delivered_input(delivered_work):
    rid, repo, store, head, appended, execution, _ = delivered_work
    repo.accept_user_message(rid, {"message_id": "queued-answer", "role": "user", "author_id": "CASE-A",
        "content_parts": [{"type": "text", "text": "Answer still in the Mailbox"}]})
    for kind in ("subagent_run", "native_turn"):
        repo.append_message(rid, {"message_id": f"msg_{kind}", "role": "agent", "author_id": rid,
            "reply_to_message_id": head, "execution_id": execution,
            "content_parts": [{"type": kind, "status": "completed", "execution_id": execution}]})

    card = repo.message(rid, "msg_subagent_run")
    assert card["reply_to_message_id"] == head
    assert card["display_reply_to_message_id"] == appended
    assert next(message for message in store.read_chat_messages(rid) if message["message_id"] == "msg_subagent_run")[
        "display_reply_to_message_id"] == appended
    assert "display_reply_to_message_id" not in repo.message(rid, "msg_native_turn")
    assert repo.reply_blocks([(rid, appended)])[(rid, appended)]["replies"] == []
    event = next(event for event in repo.events_after(rid, 0)["events"]
                 if event.get("payload", {}).get("message", {}).get("message_id") == "msg_subagent_run")
    assert event["payload"]["message"]["display_reply_to_message_id"] == appended


def test_facade_injected_page_gets_its_reply_without_loading_original(team, delivered_work):
    rid, repo, store, head, appended, execution, _ = delivered_work
    facade = team.source
    family_facade.record_relay_link(facade, "msg_facade_head", rid, head)
    family_facade.record_relay_link(facade, "msg_facade_append", rid, appended)
    repo.append_message(rid, {"message_id": "msg_correction", "role": "agent", "author_id": rid,
        "reply_to_message_id": head, "execution_id": execution,
        "content_parts": [{"type": "text", "text": "correction result"}]})
    repo.set_input_state(rid, head, "completed")
    request = {"message_id": "msg_facade_append", "role": "user", "author_id": "CASE-A"}
    page = family_facade.project_messages(facade, [request])
    assert [item["message_id"] for item in page] == ["msg_facade_append", "msg_correction"]
    assert page[1]["family_reply"]["request_message_id"] == "msg_facade_append"
    assert page[1]["display_reply_to_message_id"] == "msg_facade_append"
    single = family_facade.projected_reply(facade, "msg_correction")
    assert single["family_reply"] == page[1]["family_reply"]
    assert single["display_reply_to_message_id"] == page[1]["display_reply_to_message_id"]


def test_facade_terminal_round_with_member_only_steering(team, delivered_work):
    """A member-only follow-up owns its answer even after the facade's work ends."""
    rid, repo, _, head, appended, execution, _ = delivered_work
    facade = team.source
    request = {"message_id": "msg_facade_head", "role": "user", "author_id": "CASE-A"}
    family_facade.record_relay_link(facade, request["message_id"], rid, head)
    final_id = "msg_final_after_private_followup"
    repo.append_message(rid, {"message_id": final_id, "role": "agent", "author_id": rid,
        "reply_to_message_id": head, "execution_id": execution,
        "content_parts": [{"type": "text", "text": "Answer including the member-only correction"}]})
    repo.set_input_state(rid, head, "completed")

    assert repo.input_state(rid, head)["reply_message_ids"] == [final_id]
    assert repo.message(rid, final_id)["display_reply_to_message_id"] == appended
    page = family_facade.project_messages(facade, [request])
    assert page[0]["relay"]["state"] == "completed"
    assert [item["message_id"] for item in page] == [request["message_id"]]
    assert family_facade.projected_reply(facade, final_id) is None


def test_request_blocks_browser():
    """Native shared Chat verifies placement and a reading anchor at two widths."""
    import json
    import os
    import subprocess
    from pathlib import Path
    from management_portal.resources.portal import portal_route_script
    source = Path(__file__).resolve().parents[1] / "javascript/chat_round_rail.browser.cjs"
    result = subprocess.run(["node", str(source)], text=True, capture_output=True,
        input=json.dumps({"routeScript": portal_route_script().decode()}),
        env={**os.environ, "CHAT_REPLY_BLOCKS_ONLY": "1"}, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


def test_delivered_collaboration_keeps_user_reply_block(team, delivered_work):
    """A live reply and later results stay under the user request after a colleague arrives."""
    from management_portal.execution.appended_input_projection import materialize_delivered_input
    from management_portal.execution.contracts import ExecutionInputControl
    rid, repo, store, head, appended, execution, turn = delivered_work
    colleague = 'resident_abcdefabcdef'
    facade = team.source
    family_facade.record_relay_link(facade, 'msg_facade_user', rid, appended)
    request = {'message_id': 'msg_facade_user', 'role': 'user', 'author_id': 'CASE-A'}

    def output(identity):
        repo.append_message(rid, {'message_id': identity, 'role': 'agent', 'author_id': rid,
            'reply_to_message_id': head, 'execution_id': execution,
            'content_parts': [{'type': 'text', 'text': identity}]})

    def deliver(identity, sender):
        repo.append_message(rid, {'message_id': identity, 'role': 'user', 'author_id': sender['id'],
            'origin': {'schema': 'tfi.message-origin.v1', 'sender': sender,
                       'producer': {'kind': 'service', 'id': 'portal'}},
            'content_parts': [{'type': 'text', 'text': identity}]})
        control = ExecutionInputControl.new(execution_id=execution, actor=colleague,
            expected_turn_id=turn, source_segment_id=store.chat_message_provenance(rid, identity)['segment_id'],
            input=[{'type': 'text', 'text': identity}])
        materialize_delivered_input(store, {**control.to_payload(), 'status': 'delivered',
            'updated_at': '2026-10-01T00:00:03Z'})

    output('msg_before_collaboration')
    deliver('msg_collaboration', {'kind': 'resident', 'id': colleague})
    output('msg_after_collaboration')
    expected = ['msg_before_collaboration', 'msg_after_collaboration']
    timeline = ['msg_before_collaboration', 'msg_collaboration', 'msg_after_collaboration']
    assert [m['message_id'] for m in repo.reply_blocks([(rid, appended)])[(rid, appended)]['replies']] == timeline
    page = family_facade.project_messages(facade, [request, {
        'message_id': 'msg_facade_info', 'role': 'user', 'author_id': colleague, 'held_info': True,
    }])
    assert [m['message_id'] for m in page] == ['msg_facade_user', *timeline, 'msg_facade_info']
    context = page[2]
    assert context['origin']['sender']['id'] == colleague
    assert context['conversation_context']['request_message_id'] == 'msg_facade_user'
    assert 'family_reply' not in context
    assert family_facade.projected_reply(facade, 'msg_collaboration')['conversation_context'] == context['conversation_context']
    for identity in expected:
        assert repo.message(rid, identity)['display_reply_to_message_id'] == appended
        assert family_facade.projected_reply(facade, identity)['family_reply']['request_message_id'] == 'msg_facade_user'

    # A genuine user correction delivered by a Resident still establishes a new block.
    deliver('msg_user_correction', {'kind': 'user', 'id': 'CASE-A'})
    output('msg_after_correction')
    blocks = repo.reply_blocks([(rid, appended), (rid, 'msg_user_correction')])
    assert [m['message_id'] for m in blocks[(rid, appended)]['replies']] == timeline
    assert [m['message_id'] for m in blocks[(rid, 'msg_user_correction')]['replies']] == ['msg_after_correction']
    assert repo.message(rid, 'msg_after_correction')['reply_to_message_id'] == head


def test_runtime_exchange_keeps_trace_position_without_owning_work(delivered_work):
    rid, repo, _, head, appended, execution, _ = delivered_work
    for message in [
        {'message_id': 'before', 'role': 'agent', 'reply_to_message_id': head, 'execution_id': execution},
        {'message_id': 'fast', 'role': 'user'},
        {'message_id': 'receipt', 'role': 'system', 'reply_to_message_id': 'fast'},
        {'message_id': 'after', 'role': 'agent', 'reply_to_message_id': head, 'execution_id': execution},
    ]:
        repo.append_message(rid, {**message, 'author_id': rid,
            'content_parts': [{'type': 'text', 'text': '/fast' if message['message_id'] == 'fast' else message['message_id']}]})
    items = repo.reply_blocks([(rid, appended)])[(rid, appended)]['replies']
    assert [m['message_id'] for m in items] == ['before', 'fast', 'receipt', 'after']
    assert items[1]['conversation_context'] == items[2]['conversation_context'] == {'request_message_id': appended}
    assert repo.message(rid, 'after')['display_reply_to_message_id'] == appended
    assert items[2]['reply_to_message_id'] == 'fast'
    positions = [m['conversation_position']['ordinal'] for m in items]
    assert positions == sorted(positions)

    # A task originally sent by another Resident is also a valid work context.
    from management_portal.execution import execution_inputs
    primary = 'resident_task'
    repo.append_message(rid, {'message_id': primary, 'role': 'user', 'author_id': rid,
        'origin': {'schema': 'tfi.message-origin.v1', 'sender': {'kind': 'resident', 'id': rid},
                   'producer': {'kind': 'service', 'id': 'portal'}},
        'content_parts': [{'type': 'text', 'text': 'task'}]})
    store = get_agent_data_store()
    eid = 'execution-' + 'b' * 24
    store.begin_execution(execution_id=eid, agent_id=rid, actor_ref='CASE-A', provider='codex', started_at='2026-10-01T00:01:00Z')
    execution_inputs.attach(store, eid, [{'message_id': primary, 'role': 'primary'}])
    repo.append_message(rid, {'message_id': 'fast2', 'role': 'user', 'author_id': 'CASE-A',
        'content_parts': [{'type': 'text', 'text': '/fast'}]})
    repo.append_message(rid, {'message_id': 'receipt2', 'role': 'system', 'reply_to_message_id': 'fast2',
        'content_parts': [{'type': 'text', 'text': 'applied'}]})
    assert repo.message(rid, 'fast2')['conversation_context'] == {'request_message_id': primary}


def test_facade_direct_question_answer_injected_in_same_execution(team, delivered_work):
    from management_common.async_questions import question_message_parts
    from management_portal.execution.appended_input_projection import materialize_delivered_input
    from management_portal.execution.contracts import ExecutionInputControl
    from management_portal.society_service.resident.questions import prepare_question_answer

    rid, repo, store, head, appended, execution, turn = delivered_work
    facade = team.source
    request = {'message_id': 'msg_external_request', 'role': 'user',
               'author_id': repo.message(rid, appended)['author_id']}
    family_facade.record_relay_link(facade, request['message_id'], rid, appended)
    question_id = 'msg_direct_question'
    parts = question_message_parts('', [{'question_index': 0, 'title': 'Scope?', 'options': ['One']}],
                                   rid, question_id)
    def output(identity, content_parts):
        repo.append_message(rid, {'message_id': identity, 'role': 'agent', 'author_id': rid,
            'reply_to_message_id': head, 'execution_id': execution, 'content_parts': content_parts})
    output(question_id, parts)
    slot = parts[0]['answer_message_id']
    content, answer = prepare_question_answer(rid, {'message_id': slot, 'content_parts': [{
        'type': 'async_question_answer', 'source_message_id': question_id,
        'answers': [{'question_index': 0, 'answer': 'One'}]}]}, repo)
    repo.append_message(rid, {**answer, 'author_id': request['author_id']})
    control = ExecutionInputControl.new(execution_id=execution, actor=request['author_id'], expected_turn_id=turn,
        source_segment_id=store.chat_message_provenance(rid, slot)['segment_id'], input=[{'type': 'text', 'text': content}])
    materialize_delivered_input(store, {**control.to_payload(), 'status': 'delivered', 'updated_at': '2026-10-01T00:00:04Z'})
    output('msg_after_answer', [{'type': 'text', 'text': 'continued'}])
    shown = family_facade.project_messages(facade, [request])
    assert [item['message_id'] for item in shown] == [request['message_id'], question_id, 'msg_after_answer']
    assert shown[1]['content_parts'][0]['state'] == 'answered'
    assert shown[2]['family_reply']['response_input_message_id'] == slot
    assert family_facade.projected_reply(facade, 'msg_after_answer')['family_reply'] == shown[2]['family_reply']
