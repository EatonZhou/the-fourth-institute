"""
:module: execution.scheduled-triggered
"""
from __future__ import annotations

import pytest

from management_common.async_questions import question_set
from management_portal.execution.agent_data.data_projection import AgentDataProjector
from management_portal.execution.agent_data.data_store import AgentDataStore, stable_segment_id
from management_portal.execution.message_projection import model_message_id, project_message
from management_portal.society_service.resident.conversation_records import message_from_storage
from tests.support.agent_data_projection_test_support import _turn_request, _runtime_session, _invocation, capture_reply
from tests.support.resident_execution_test_support import resident_record


@pytest.mark.parametrize('text', ['', '请选择下一步。'])
def test_native_async_questions_survive_completion_and_reload(text, resident_record):
    """Native question-only and mixed messages remain answerable after the turn.

    :module: execution.service
    :importance: P1
    :design: decision_1e2eb869bc10
    """
    store = AgentDataStore()
    request = _turn_request(resident_record['resident_id'])
    projector = AgentDataProjector(store)
    session = _runtime_session(request, 'question-session')
    projector.begin(request, session)
    projector.observe_invocation(request.execution_id, _invocation(request, session), [])
    event = {'method': 'item/completed', 'params': {'turnId': 'turn-card', 'item': {
        'type': 'agentMessage', 'id': 'call-native-card', 'phase': 'final_answer',
        'delivery': 'async', 'text': text,
        'questions': [{'title': '是否继续？', 'options': ['继续', '暂停']}],
    }}}
    from management_portal.execution.backend_contracts import BackendContext
    events = []
    context = BackendContext(
        emit_event=lambda kind, details: events.append({
            'type': kind, 'details': details, 'sequence': len(events) + 1,
            'execution_id': request.execution_id,
        }),
        cancellation_requested=lambda: False,
        set_interrupt_target=lambda *_args: None,
        provider_event_observer=lambda provider, session_id, route, observed: projector.observe(
            provider=provider, backend_route_id=route, backend_session_id=session_id,
            execution_id=request.execution_id, event=observed),
    )
    for _ in range(2):
        context.observe_provider_event(event, provider='codex', backend_route_id='zero',
                                       backend_session_id='question-session')
    final_id = capture_reply(projector, request, "reply-item", '检查已完成。')
    assert projector.complete(execution_id=request.execution_id, backend_session_id='question-session',
                                 backend_route_id='zero', turn_id='turn-card') == ""
    assert store.segment(final_id)['content'] == '检查已完成。'
    # Resident output capture intentionally waits for ordered Conversation
    # delivery before appending to Chat. Reload the captured fact from SQL,
    # then deliver through that same Chat owner.
    segment_id = stable_segment_id('provider-model', request.execution_id,
                                  'call-native-card')
    segment = store.segment(segment_id)
    from tests.support.execution_test_support import execution_outputs_from_events
    from management_portal.society_service.resident import execution_engine_domain as resident_execution_engine_domain, execution_work as resident_execution_work
    resident_execution_work.write(resident_record, {
        'execution_id': request.execution_id, 'status': 'running', 'actor': request.actor, 'queue': [],
        'submitted_at': '2026-11-03T00:00:00Z',
    })
    outputs = execution_outputs_from_events(events)
    for _ in range(2):
        delivered = resident_execution_engine_domain.persist_execution_display_messages(
            request.agent_id, request.execution_id, outputs)
        assert delivered[0]['message_id'] == segment['metadata']['message']['message_id']
    reloaded = AgentDataStore()
    segment_ids = reloaded.sequence_segment_ids(reloaded.trace_sequence_id(request.agent_id))
    assert segment_ids.count(segment_id) == 1
    segments = [reloaded.segment(sid) for sid in segment_ids]
    messages = [project_message(s['segment_id'], s['metadata']['message'], s['content'])
                for s in segments if s['segment_type'] == 'model' and s.get('metadata', {}).get('message')]
    cards = [message_from_storage(m) for m in messages if m.get('role') == 'agent']
    cards = [m for m in cards if question_set(m)]
    assert len(cards) == 1, messages
    card = question_set(cards[0])
    assert card['questions'][0]['title'] == '是否继续？'
    assert card['questions'][0]['options'] == ['继续', '暂停']
    assert 'credentials' not in card['questions'][0]
    assert card['answer_message_id']
    from management_portal.society_service.resident.questions import prepare_question_answer
    from management_portal.society_service.resident import conversation_stream as resident_conversation_stream
    answer = {'message_id': card['answer_message_id'], 'role': 'user', 'content_parts': [
        {'type': 'async_question_answer', 'source_message_id': cards[0]['message_id'],
         'answers': [{'question_index': 0, 'answer': '继续'}]},
    ]}
    assert prepare_question_answer(request.agent_id, answer,
                                   resident_conversation_stream.get_repository())[1]['role'] == 'user'
    if text:
        assert any(p.get('text', '').strip() == text for p in cards[0]['content_parts'])


def test_native_async_notification_and_final_reply_have_distinct_message_ids(resident_record):
    store = AgentDataStore()
    request = _turn_request(resident_record['resident_id'])
    projector = AgentDataProjector(store)
    session = _runtime_session(request, 'notification-session')
    projector.begin(request, session)
    projector.observe_invocation(request.execution_id, _invocation(request, session), [])
    event = {'method': 'item/completed', 'params': {'turnId': 'turn-notification', 'item': {
        'type': 'agentMessage', 'id': 'call-notification', 'phase': 'final_answer',
        'delivery': 'async', 'text': '后台任务已完成',
    }}}
    for _ in range(2):
        projector.observe(provider='codex', backend_route_id='zero',
                          backend_session_id='notification-session',
                          execution_id=request.execution_id, event=event)
    final_id = capture_reply(projector, request, "reply-item", '检查已完成。')
    assert projector.complete(execution_id=request.execution_id, backend_session_id='notification-session',
                                 backend_route_id='zero', turn_id='turn-notification') == ""
    notification_id = stable_segment_id('provider-model', request.execution_id, 'call-notification')
    notification = store.segment(notification_id)
    final = store.segment(final_id)
    assert notification['content'] == '后台任务已完成'
    assert notification['metadata']['message']['message_id'] == model_message_id(
        request.execution_id, 'call-notification')
    assert final['metadata']['message']['message_id'] != notification['metadata']['message']['message_id']


@pytest.mark.parametrize("status", ["failed", "cancelled"])
def test_interrupted_capture_reaches_conversation_once(status, resident_record):
    from management_portal.society_service.resident import execution_engine_domain, execution_work

    store = AgentDataStore()
    request = _turn_request(resident_record["resident_id"])
    projector = AgentDataProjector(store)
    session = _runtime_session(request, "interrupted-session")
    projector.begin(request, session)
    projector.observe_invocation(request.execution_id, _invocation(request, session), [])
    for i, phase in enumerate(["commentary", "final_answer"]):
        projector.observe(provider="codex", backend_route_id="zero", backend_session_id="interrupted-session",
                          execution_id=request.execution_id, event={
                              "timestamp": f"2026-11-03T00:00:0{i}Z", "method": "item/completed",
                              "params": {"turnId": "t", "item": {"id": str(i), "type": "agentMessage",
                                         "phase": phase, "text": phase}}})
    def read():
        return store.undelivered_interrupted_outputs(request.agent_id, request.execution_id)

    assert read() == []
    store.finish_execution(request.execution_id, status=status)
    execution_work.write(resident_record, {"execution_id": request.execution_id, "status": "running",
                         "actor": request.actor, "queue": [], "submitted_at": "2026-11-03T00:00:00Z"})
    outputs = read()
    assert [output["text"] for output in outputs] == ["commentary", "final_answer"]
    delivered = execution_engine_domain.persist_execution_display_messages(request.agent_id, request.execution_id, outputs)
    assert [row["message_id"] for row in delivered] == [output["output_id"] for output in outputs]
    assert read() == []


@pytest.mark.parametrize("takeover", [False, True])
def test_generated_images_follow_final_answer_and_reopen(resident_record, tmp_path, monkeypatch, takeover):
    """A text-only final answer carries the turn's original images into live and stored Chat.

    :module: execution.persistence
    :importance: P1
    :design: decision_b1ab45c4b3ec
    """
    import base64
    import json
    from management_common.upload import chat_images
    from management_portal.society_service import workspace_domain
    from management_portal.society_service.resident import execution_engine_domain, execution_work

    root = tmp_path / 'resident_chat_images'
    monkeypatch.setattr(chat_images, 'chat_image_root', lambda: root)
    monkeypatch.setattr(workspace_domain, 'CHAT_IMAGE_CACHE_ROOT', root)
    rid = resident_record["resident_id"]
    request = _turn_request(rid)
    store = AgentDataStore()
    projector = AgentDataProjector(store)
    session = _runtime_session(request, 'images-session')
    started = '2026-11-03T00:00:00Z'
    projector.begin(request, session, created_at=started)
    projector.observe_invocation(request.execution_id, _invocation(request, session), [])
    png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='

    def observe(item, origin='live'):
        projector.observe(provider='codex', execution_id=request.execution_id,
                          backend_session_id='images-session', backend_route_id='zero',
                          event={'origin': origin, 'method': 'item/completed',
                                 'params': {'turnId': 'turn-images', 'item': item}})

    image = {'type': 'imageGeneration', 'status': 'completed', 'id': 'draw', 'result': png}
    observe({**image, 'id': 'bad', 'result': 'invalid'})
    observe({**image, 'id': 'failed', 'status': 'failed'})
    observe({**image, 'id': 'error', 'success': False})
    observe({**image, 'id': 'view', 'type': 'imageView'})
    assert not root.exists()
    observe(image)
    if takeover:
        projector = AgentDataProjector(AgentDataStore())
        projector.begin(request, session, recovery=True, created_at=started)
    observe({**image, 'result': ''}, 'turn_snapshot')
    if not takeover:
        observe({**image, 'id': 'again'})
    observe({'type': 'agentMessage', 'id': 'progress', 'phase': 'commentary', 'text': 'working'})
    mid = model_message_id(request.execution_id, 'answer')
    capture_reply(projector, request, 'answer', '已生成。')
    execution_work.write(resident_record, {
        'execution_id': request.execution_id, 'status': 'running', 'actor': request.actor, 'queue': [],
        'submitted_at': '2026-11-03T00:00:00Z',
    })
    outputs = [{'output_id': model_message_id(request.execution_id, 'progress'), 'text': 'working'},
               {'output_id': mid, 'text': '已生成。', 'phase': 'final_answer'}]
    for _ in range(2):
        live = execution_engine_domain.persist_execution_display_messages(rid, request.execution_id, outputs)
        assert [p["type"] for p in live[0]["content_parts"]] == ["text"]
        parts = live[1]["content_parts"]
        assert [p["type"] for p in parts] == ["text", "image"]
        assert parts[0]["text"] == "已生成。" and parts[1]["generated"]
        assert png not in json.dumps(live)
    messages = AgentDataStore().read_chat_messages(rid)
    assert [message_from_storage(m)["content_parts"] for m in messages if m['message_id'] == mid] == [parts]
    assert len(list(root.rglob("*.png"))) == 1

    def identity(resident_id, actor):
        if actor == "reader" and resident_id == rid:
            return {"resident_id": rid}
        raise PermissionError()

    monkeypatch.setattr(workspace_domain.resident_domain_port, "resolve_resident_identity", identity)
    path, mime = workspace_domain.resolve_workspace_pasted_image(parts[1]['file_id'], 'reader')
    assert mime == 'image/png' and path.read_bytes() == base64.b64decode(png)
    with pytest.raises(PermissionError):
        workspace_domain.resolve_workspace_pasted_image(parts[1]['file_id'], 'other')

    if not takeover:
        from pathlib import Path
        import subprocess
        from management_portal.resources.portal import portal_route_script

        payload = {'routeScript': portal_route_script().decode(), 'generated': {
            'live': live[1], 'history': next(message_from_storage(m) for m in messages if m['message_id'] == mid),
            'png': base64.b64encode(path.read_bytes()).decode(),
        }}
        result = subprocess.run(
            ['node', str(Path(__file__).resolve().parents[1] / 'javascript/chat_round_rail.browser.cjs')],
            input=json.dumps(payload), capture_output=True, text=True, timeout=70,
        )
        assert result.returncode == 0, result.stdout + result.stderr
