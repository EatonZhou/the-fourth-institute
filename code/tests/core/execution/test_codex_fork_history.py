"""
:module: platform.core
"""
from __future__ import annotations

import copy
import json
from dataclasses import replace
from unittest import mock

import pytest

from management_portal.execution.providers.codex.history import response_items_from_segments
from management_portal.execution.providers.codex.history_delivery import CodexHistoryDelivery
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.execution.backend_contracts import BackendContext
from management_portal.execution.providers.codex.backend import CodexBackend
from tests.support.agent_data_projection_test_support import _turn_request, _runtime_session, _invocation


def test_legacy_codex_setup_records_are_not_conversation_items():
    def injected(kind, content):
        return {"segment_type": "harness", "content": content,
                "metadata": {"source": "codex_native_record", "kind": "provider_injected",
                             "role": "system", "injection_type": kind}}

    environment = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "env"}]}
    history = [
        {"segment_type": "input", "content": "before"},
        injected("base_instructions", {"text": "old settings", "provenance": {}}),
        injected("dynamic_tools", [{"type": "function", "name": "old_tool"}]),
        injected("turn_context", {"cwd": "old", "model": "old"}),
        injected("environment_context", environment),
        {"segment_type": "model", "content": "after"},
    ]
    original = copy.deepcopy(history)
    assert response_items_from_segments(history) == [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "before"}]},
        environment,
        {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "after"}]},
    ]
    assert history == original
    with pytest.raises(ValueError, match="unsupported historical harness content"):
        response_items_from_segments([injected("unknown", {"text": "do not drop"})])


def test_compacted_multimodal_history_is_not_converted_to_user_text_contracts(subtests, isolated_portal_case):
    """压缩后的多模态历史原样重放，不转成用户文本，未知片段类型报错"""
    with subtests.test(contract='test_compacted_multimodal_history_is_not_converted_to_user_text'), isolated_portal_case() as case_path:
        image = 'data:image/png;base64,' + 'A' * 1_176_028
        replacement = [
            {'type': 'compaction', 'encrypted_content': 'opaque-compaction'},
            {'type': 'message', 'role': 'user', 'content': [
                {'type': 'input_text', 'text': 'Compare these diagrams'},
                {'type': 'input_image', 'image_url': image, 'detail': 'original'},
            ]},
            {'type': 'message', 'role': 'assistant', 'phase': 'final_answer',
             'content': [{'type': 'output_text', 'text': 'Original answer /files/a.pdf'}]},
        ]
        segments = [
            {'segment_id': 'compact', 'segment_type': 'compaction',
             'content': {'replacement_history': replacement}},
            {'segment_id': 'question', 'segment_type': 'input', 'content': 'What changed?'},
            {'segment_id': 'answer', 'segment_type': 'model', 'content': 'The blue node.',
             'metadata': {'kind': 'final_answer'}},
        ]
        original = copy.deepcopy(segments)
        items = response_items_from_segments(segments)
        assert items[:3] == replacement
        assert items[3]['role'] == 'user'
        assert 'id' not in items[3]
        assert items[4]['role'] == 'assistant'
        assert items[4]['phase'] == 'final_answer'
        assert items[0]['encrypted_content'] == 'opaque-compaction'
        assert items[1]['content'][1]['image_url'] == image
        assert max(len(part['text']) for item in items for part in item.get('content', [])
                   if 'text' in part) < 100
        assert segments == original
        items[1]['content'][0]['text'] = 'mutated'
        assert segments == original
    prompt = {'segment_type': 'input', 'content': 'question'}
    answer = {'segment_type': 'model', 'content': 'answer'}
    assert response_items_from_segments([prompt, {
        'segment_type': 'model', 'metadata': {'kind': 'reasoning'},
        'content': {'summary': ['first'], 'text': ['body']},
    }, answer]) == response_items_from_segments([prompt, answer])
    assert [item['role'] for item in response_items_from_segments([
        {'segment_type': 'input', 'metadata': {'role': role}, 'content': role}
        for role in ('developer', 'system', 'user')
    ])] == ['developer', 'system', 'user']
    with subtests.test(contract='test_unknown_segment_is_not_silently_dropped_or_stringified'), isolated_portal_case() as case_path:
        with pytest.raises(ValueError, match='unsupported'):
            response_items_from_segments([
                {'segment_id': 'unknown', 'segment_type': 'artifact', 'content': {'file': '/a'}},
            ])


def test_tools_keep_call_identity_arguments_and_multimodal_output(subtests, isolated_portal_case):
    """工具调用重放保留调用 ID、参数、命名空间和多模态输出"""
    for namespace in ['mcp', '']:
        with subtests.test(namespace=namespace), isolated_portal_case() as case_path:
            image = 'data:image/jpeg;base64,ZmFrZQ=='
            items = response_items_from_segments([{
                'segment_id': 'tool', 'segment_type': 'tool',
                'content': {'call_id': 'call-original', 'tool_namespace': namespace,
                            'tool_name': 'inspect', 'input': {'arguments': {'path': '/a'}},
                            'result': {'result': {'content': [
                                {'type': 'text', 'text': 'diagram'},
                                {'type': 'image', 'mimeType': 'image/jpeg', 'data': 'ZmFrZQ=='},
                            ]}}, 'error': None},
            }])
            call, output = items
            assert call['type'] == 'function_call'
            assert 'id' not in call
            assert call['call_id'] == output['call_id'] == 'call-original'
            assert call['name'] == 'inspect'
            if namespace:
                assert call['namespace'] == namespace
            else:
                assert 'namespace' not in call
            assert json.loads(call['arguments']) == {'path': '/a'}
            assert output['type'] == 'function_call_output'
            assert output['output'] == [
                {'type': 'input_text', 'text': 'diagram'},
                {'type': 'input_image', 'image_url': image},
            ]


def test_reasoning_replay_never_requires_an_unpersisted_item(subtests, isolated_portal_case):
    """重放推理时不引用未持久化的条目 ID，仅传递有原生密文的推理"""
    for compacted in [False, True]:
        for encrypted in [False, True]:
            with subtests.test(compacted=compacted, encrypted=encrypted), isolated_portal_case() as case_path:
                item = {'type': 'reasoning', 'id': 'rs_unpersisted',
                        'summary': [{'type': 'summary_text', 'text': 'original summary'}],
                        'content': [{'type': 'reasoning_text', 'text': 'original body'}]}
                if encrypted:
                    item['encrypted_content'] = 'opaque-native-content'
                original = copy.deepcopy(item)
                segment = {'segment_id': 'reasoning', 'segment_type': 'model', 'content': item}
                if compacted:
                    segment.update(segment_type='compaction', content={'replacement_history': [item]})
                if encrypted:
                    assert response_items_from_segments([segment]) == [original]
                else:
                    assert response_items_from_segments([segment]) == []
                assert item == original


def test_reasoning_without_ciphertext_stays_out_of_import(subtests, isolated_portal_case):
    """无密文的推理记录不进入 Provider 重放"""
    for content in [None, [], [{'text': 123}]]:
        with subtests.test(content=content), isolated_portal_case() as case_path:
            assert response_items_from_segments([{
                'segment_id': 'invalid', 'segment_type': 'model',
                'content': {'type': 'reasoning', 'id': 'rs_unpersisted', 'content': content},
            }]) == []


def test_canonical_reasoning_placeholder_stays_in_trace(subtests, isolated_portal_case):
    """有无摘要的推理占位记录均保留在轨迹中"""
    for summary in [[], ['summary']]:
        with subtests.test(summary=summary), isolated_portal_case() as case_path:
            assert response_items_from_segments([{
                'segment_type': 'model', 'metadata': {'kind': 'reasoning'},
                'content': {'encrypted': True, 'summary': summary},
            }]) == []


def test_unrecoverable_compaction_fails_before_any_provider_call(subtests, isolated_portal_case):
    """缺少有效 replacement_history 的压缩记录在调用 Provider 前报错"""
    for content in [{}, {'replacement_history': None}, {'replacement_history': 'text'}]:
        with subtests.test(content=content), isolated_portal_case() as case_path:
            with pytest.raises(ValueError, match='replacement_history'):
                response_items_from_segments([
                    {'segment_id': 'compact', 'segment_type': 'compaction', 'content': content},
                ])


def _delivery(store, refs, send, execution='execution-one'):
    return CodexHistoryDelivery(
        references=refs, route_id='route-test', agent_id='resident-test',
        actor='test-owner', execution_id=execution, send=send, store=store,
    )


@pytest.mark.parametrize("explicit", [False, True])
def test_import_source_records_resident_settings_at_admission(explicit):
    from management_portal.execution.agent_data.data_executions import record_execution_submission_in

    options = {"runtime_settings": {"model": "nested", "reasoning_effort": "medium"}}
    if explicit:
        options.update(model="override", reasoning_effort="high")
    request = replace(_turn_request("parent"), runtime_options=options)
    store = AgentDataStore()
    store.reserve_execution(execution_id=request.execution_id, agent_id=request.agent_id,
                            actor_ref=request.actor, provider=request.provider)
    with store.database.transaction() as connection:
        record_execution_submission_in(connection, request, request_digest="0" * 64,
                                       submitted_at="2026-01-01T00:00:00Z")
    assert store.execution(request.execution_id)["model"] == ("override" if explicit else "nested")
    assert store.execution(request.execution_id)["reasoning_effort"] == ("high" if explicit else "medium")


def test_full_window_first_then_reduce_to_bounded_suffix_on_overflow():
    store = AgentDataStore()
    source = [store.put_segment(segment_type="input", content=f"turn-{i} " * 1000) for i in range(5)]
    tail = store.put_segment(segment_type="input", content="new question")
    store.append_agent_segments("child", [*source, tail], actor_ref="owner")
    sent = []
    refs = [{"segment_id": sid} for sid in source]
    delivery = CodexHistoryDelivery(references=refs, route_id="route", agent_id="child",
        actor="owner", execution_id="first", context_window_tokens=16, automatic=True,
        send=lambda _, items: sent.append(items), store=store)
    delivery.initialize("thread")
    delivery.initialize("thread")
    assert sent == [response_items_from_segments(store.fork_context_segments(refs))]
    checkpoints = []
    def compact(items):
        checkpoints.append(items)
        return [{"type":"compaction","encrypted_content":f"new-{len(checkpoints)}"}]
    result = delivery.compact_prefix(4600, compact, attempt_id="turn-1")
    assert len(checkpoints) == 1
    assert result == [{"type":"compaction","encrypted_content":"new-1"}, *sent[0][len(checkpoints[0]):]]
    remaining = delivery.remaining_references
    assert remaining[1:] == refs[-1:]
    assert response_items_from_segments(store.fork_context_segments(remaining)) == result
    delivery.remaining_references = []
    assert result == delivery.compact_prefix(4600, compact, attempt_id="turn-1")
    assert delivery.remaining_references == remaining
    assert len(checkpoints) == 1
    successor = CodexHistoryDelivery(references=remaining, route_id="route", agent_id="child",
        actor="owner", execution_id="successor", automatic=True, send=lambda *_: None, store=store)
    result = successor.compact_prefix(4600, compact, attempt_id="turn-2")
    assert checkpoints[1][0]["encrypted_content"] == "new-1"
    assert result[0]["encrypted_content"] == "new-2"
    current = store.agent_context_snapshot("child")["segments"]
    assert response_items_from_segments(current[:-1]) == result
    assert current[-1]["segment_id"] == tail
    retry = CodexHistoryDelivery(references=successor.remaining_references, route_id="route", agent_id="child",
        actor="owner", execution_id="retry", automatic=True, send=lambda *_: None, store=store)
    with pytest.raises(ValueError, match="cannot advance"):
        retry.compact_prefix(1, compact, attempt_id="turn-4")
    assert len(checkpoints) == 2


def test_automatic_window_evidence_starts_at_last_compaction():
    from management_portal.society_service.resident.context_evidence import project_context_evidence

    store = AgentDataStore()
    old = store.put_segment(segment_type="input", content="before the checkpoint")
    checkpoint = store.put_segment(segment_type="compaction", content_type="application/json",
        content={"replacement_history": [{"type": "compaction", "encrypted_content": "summary"}]})
    tail = store.put_segment(segment_type="input", content="recent")
    ids = [old, checkpoint, tail]
    store.append_agent_segments("resident-window", ids, actor_ref="owner")
    sent = []
    CodexHistoryDelivery(references=[{"segment_id": sid} for sid in ids], route_id="route",
        agent_id="resident-window", actor="owner", execution_id="execution", store=store,
        automatic=True, send=lambda _, items: sent.append(items)).initialize("thread")
    assert len(sent) == 1 and len(sent[0]) == 2
    evidence = project_context_evidence(store.context_evidence_snapshot("resident-window"))
    assert len(evidence["fork_deliveries"]) == 2
    for record in evidence["fork_deliveries"]:
        assert record["matches_recorded_digest"] is True
        assert record["window_start_segment_id"] == checkpoint
        assert [ref["segment_id"] for ref in record["references"]] == ids


def test_import_ack_survives_new_worker_and_new_execution_contracts(tmp_path, subtests, isolated_portal_case):
    """历史导入回执跨 Worker 和执行保留并按账户与线程区分，结果不明时不盲目重导"""
    with subtests.test(contract='test_import_ack_survives_new_worker_and_new_execution'), isolated_portal_case() as case_path:
        tmp_path = case_path
        store = AgentDataStore()
        identity = store.put_segment(segment_type='input', content='original question')
        refs = [{'segment_id': identity}]
        sent = []
        _delivery(store, refs, lambda thread, items: sent.append((thread, items))).initialize('child')
        restarted = AgentDataStore()
        _delivery(restarted, refs, lambda *args: pytest.fail('duplicate import'), 'execution-two').initialize('child')
        _delivery(restarted, refs, lambda thread, items: sent.append((thread, items))).initialize('other-child')
        assert [thread for thread, _ in sent] == ['child', 'other-child']
        other = store.put_segment(segment_type='input', content='different window')
        extended = refs + [{'segment_id': other}]
        _delivery(store, extended, lambda thread, items: sent.append((thread, items))).initialize('child')
        assert [i['content'][0]['text'] for i in sent[-1][1]] == ['different window']
        _delivery(store, extended[1:], lambda *args: pytest.fail('repeated suffix')).initialize('child')
        with pytest.raises(ValueError, match='requested order'):
            _delivery(store, list(reversed(extended)), lambda *args: pytest.fail('reordered')).initialize('child')
    with subtests.test(contract='test_lost_import_ack_is_not_blindly_retried'), isolated_portal_case() as case_path:
        tmp_path = case_path
        store = AgentDataStore()
        identity = store.put_segment(segment_type='input', content='original question')
        refs = [{'segment_id': identity}]
        sent = []
        def lose_reply(thread, items):
            sent.append(items)
            raise ConnectionError('reply lost after server accepted import')
        with pytest.raises(ConnectionError):
            _delivery(store, refs, lose_reply).initialize('child')
        with pytest.raises(RuntimeError, match='outcome is unknown'):
            _delivery(store, refs, lambda *args: pytest.fail('duplicate import')).initialize('child')
        assert len(sent) == 1
    with subtests.test(contract='test_import_receipts_are_scoped_to_account_and_thread'), isolated_portal_case() as case_path:
        tmp_path = case_path
        store = AgentDataStore()
        identity = store.put_segment(segment_type='input', content='frozen question')
        sent = []
        for route_id in ['account-one', 'account-three', 'account-one']:
            delivery = CodexHistoryDelivery(
                references=[{'segment_id': identity}], route_id=route_id,
                agent_id='resident-test', actor='test-owner', execution_id='execution-test',
                send=lambda thread, items: sent.append((thread, items)), store=store,
            )
            delivery.initialize('same-thread-id')
        assert len(sent) == 2
        assert sent[0] == sent[1]
    with subtests.test(contract='test_serializer_change_does_not_reinject_an_already_imported_window'), isolated_portal_case() as case_path:
        tmp_path = case_path
        store = AgentDataStore()
        identity = store.put_segment(segment_type='input', content='frozen question')
        delivery = _delivery(store, [{'segment_id': identity}], lambda *args: None)
        with mock.patch('management_portal.execution.providers.codex.history_delivery.response_items_from_segments',
                        return_value=[{'type': 'reasoning', 'id': 'rs_legacy'}]):
            delivery.initialize('child')
        delivery.send = lambda *args: pytest.fail('must not append a second history')
        delivery.initialize('child')
    with subtests.test(contract='test_invalid_history_does_not_record_an_import_intent'), isolated_portal_case() as case_path:
        tmp_path = case_path
        store = AgentDataStore()
        broken = store.put_segment(segment_type='compaction', content={}, content_type='application/json')
        with pytest.raises(ValueError, match='replacement_history'):
            _delivery(store, [{'segment_id': broken}], lambda *args: pytest.fail('invalid import')).initialize('child')
        good = store.put_segment(segment_type='input', content='valid window')
        sent = []
        _delivery(store, [{'segment_id': good}], lambda *args: sent.append(args)).initialize('child')
        assert len(sent) == 1


def test_codex_backend_delivers_database_items_separately_from_first_user_message(tmp_path):
    """codex 后端把数据库历史单独导入线程，首条用户消息只含新问题"""
    store = AgentDataStore()
    image = 'data:image/png;base64,' + 'A' * 1_176_028
    replacement = [{'type': 'message', 'role': 'user', 'content': [
        {'type': 'input_text', 'text': 'earlier question'},
        {'type': 'input_image', 'image_url': image},
    ]}]
    compact = store.put_segment(segment_type='compaction', content_type='application/json',
                                content={'replacement_history': replacement})
    request = replace(_turn_request('resident_typed_child'), prompt='first new question',
                      metadata={'fork_context_input': {'segments': [{'segment_id': compact}],
                                                        'prompt': 'first new question'}})
    session = _runtime_session(request, 'child-session')
    client = mock.Mock()
    sent = []
    def run_turn(thread, prompt, **kwargs):
        kwargs['history_initializer'](thread)
        sent.append(prompt)
        kwargs['turn_started_callback']('child-turn')
        return mock.Mock(thread_id=thread, turn_id='child-turn', response='done', token_usage={})
    client.run_turn.side_effect = run_turn
    registry = mock.Mock()
    registry.get.return_value = mock.Mock(account_id='zero', socket_path=tmp_path / 'fake.sock')
    registry.find_thread_rollout.return_value = None
    backend = CodexBackend(account_registry=registry, client_factory=lambda _: client)
    context = BackendContext(emit_event=lambda *_: None, cancellation_requested=lambda: False,
                             set_interrupt_target=lambda *_: None)
    with mock.patch('management_portal.execution.providers.codex.history_delivery.get_agent_data_store', return_value=store):
        result = backend.execute(_invocation(request, session), context)
    assert result.output['message'] == 'done'
    assert sent == ['first new question']
    imports = [call for call in client.request.call_args_list if call.args[0] == 'thread/inject_items']
    assert len(imports) == 1
    assert imports[0].args[1] == {'threadId': 'child-session', 'items': replacement}


@pytest.mark.parametrize("forked", [True, False])
def test_a_lost_zero_turn_fork_thread_is_replaced_on_the_first_turn(tmp_path, forked):
    """Fork 子 Resident 未用过的线程丢失时首轮换新线程并导入历史，普通会话丢失仍报错"""
    from management_portal.execution.providers.codex_app_server_protocol import CodexAppServerError, CodexThreadNotFound
    from management_portal.execution.agent_data.data_projection import AgentDataProjector
    from management_portal.execution.session.manager import SessionManager

    store = AgentDataStore()
    replacement = [{'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'earlier'}]}]
    compact = store.put_segment(segment_type='compaction', content_type='application/json',
                                content={'replacement_history': replacement})
    metadata = {'fork_context_input': {'segments': [{'segment_id': compact}], 'prompt': 'first question'}} if forked else {}
    request = replace(_turn_request('resident_typed_child'), prompt='first question', metadata=metadata)
    if forked:
        store.append_agent_segments(request.agent_id, [compact], actor_ref=request.actor)
    sessions = SessionManager(agent_data=store)
    sessions.bind_session(request.session.binding_id, provider='codex', backend_route_id='zero',
                          backend_session_id='lost-thread', )
    session = sessions.prepare(request)
    projector = AgentDataProjector(store)
    projector.begin(request, session)
    projector.observe_invocation(request.execution_id, _invocation(request, session), [])
    client = mock.Mock()
    turns = []

    def run_turn(thread, prompt, **kwargs):
        turns.append(thread)
        if thread == 'lost-thread':
            raise CodexThreadNotFound('Codex app-server request failed: thread not found: lost-thread')
        if kwargs.get('history_initializer'):
            kwargs['history_initializer'](thread)
        projector.observe(
            provider='codex', backend_route_id='zero', backend_session_id=thread,
            execution_id=request.execution_id,
            event={'method': 'turn/started', 'params': {'turn': {'id': 'child-turn'}}},
        )
        kwargs['turn_started_callback']('child-turn')
        return mock.Mock(thread_id=thread, turn_id='child-turn', response='done', token_usage={})
    client.run_turn.side_effect = run_turn
    client.start_thread.return_value = {'thread': {'id': 'replacement-thread'}}
    registry = mock.Mock()
    registry.get.return_value = mock.Mock(account_id='zero', socket_path=tmp_path / 'fake.sock')
    registry.find_thread_rollout.return_value = None
    backend = CodexBackend(account_registry=registry, client_factory=lambda _: client)
    events = []
    context = BackendContext(emit_event=lambda kind, details: events.append(kind), cancellation_requested=lambda: False,
                             set_interrupt_target=lambda *_: None)
    with mock.patch('management_portal.execution.providers.codex.history_delivery.get_agent_data_store', return_value=store):
        if not forked:
            # Only a Fork child's never-used thread is replaceable; a lost ordinary session stays an error.
            with pytest.raises(CodexAppServerError):
                backend.execute(_invocation(request, session), context)
            assert turns == ['lost-thread'] and not client.start_thread.called
            return
        result = backend.execute(_invocation(request, session), context)
    assert turns == ['lost-thread', 'replacement-thread']
    assert result.backend_session_id == 'replacement-thread'
    assert 'fork_thread_replaced' in events
    imports = [call for call in client.request.call_args_list if call.args[0] == 'thread/inject_items']
    assert [call.args[1]['threadId'] for call in imports] == ['replacement-thread']
    # The answer is not enough: completion must persist the recovered binding,
    # and the next request must resume that same thread.
    projector.complete(execution_id=request.execution_id, backend_session_id=result.backend_session_id,
                       backend_route_id=result.backend_route_id, turn_id='child-turn')
    sessions.complete(request, session, backend_session_id=result.backend_session_id,
                      backend_route_id=result.backend_route_id)
    assert sessions.prepare(request).backend_session_id == 'replacement-thread'
    assert not sessions.provider_binding(f'recovery:{request.execution_id}')


@pytest.mark.parametrize('reason', ['accepted', 'concurrent_replacement'])
def test_empty_thread_recovery_cannot_reset_used_or_concurrently_replaced_binding(reason):
    """已接受输入或已被并发替换的会话绑定不能被空线程恢复重置"""
    from management_portal.execution.session.manager import SessionManager
    store = AgentDataStore()
    sessions = SessionManager(agent_data=store)
    request = _turn_request('resident_recovery_guard')
    sessions.bind_session(request.session.binding_id, provider='codex', backend_route_id='zero',
                          backend_session_id='original', )
    session = sessions.prepare(request)
    if reason == 'accepted':
        store.begin_execution(execution_id='accepted-execution', agent_id=request.agent_id,
                              actor_ref=request.actor, provider='codex', started_at='2026-10-08T00:00:00Z')
        store.bind_execution_provider_session('accepted-execution', provider_session_ref=session.provider_session_ref)
        store.record_input_acceptance('accepted-execution', agent_id=request.agent_id, provider_turn_id='accepted-turn')
        expected_thread = 'original'
    else:
        sessions.bind_session('prepared', provider='codex', backend_route_id='zero',
                              backend_session_id='concurrent', )
        sessions.replace_session(request.session.binding_id, 'prepared')
        expected_thread = 'concurrent'
    with pytest.raises(RuntimeError):
        sessions.replace_unaccepted_session(request, session, backend_session_id='unwanted', backend_route_id='zero')
    assert sessions.prepare(request).backend_session_id == expected_thread
    assert not sessions.provider_binding(f'recovery:{request.execution_id}')


@pytest.mark.parametrize('failure', ['missing_thread', 'missing_rollout', 'missing_source_rollout', 'missing_history', 'other_error'])
def test_explicit_fork_recovers_a_missing_source_only_from_recorded_context(tmp_path, failure):
    """显式会话重建在源线程丢失时仅使用已记录上下文

    显式会话重建在源线程丢失时仅使用已记录上下文；覆盖真实格式、重放及边界行为。

    :module: execution.persistence
    :importance: P1
    :design: decision_b1ab45c4b3ec
    """
    from management_portal.execution.providers.codex_app_server_protocol import CodexAppServerError, CodexThreadNotFound
    from tests.support.live_trace_support import AGENT, _turn

    store, _, _, _ = _turn('codex')
    source_thread = 'unrecorded-thread' if failure == 'missing_history' else 'thread-native'
    request = replace(_turn_request(AGENT), operation='fork')
    session = replace(_runtime_session(request, source_thread), backend_route_id='one')
    client = mock.Mock()
    error = 'request denied' if failure == 'other_error' else f'thread not found: {source_thread}'
    if failure == 'missing_rollout':
        error = f'no rollout found for thread id {source_thread}'
    if failure == 'missing_source_rollout':
        error = f'invalid paginated history lineage for {source_thread}: missing source rollout'
    client.fork_thread.side_effect = (CodexAppServerError if failure == 'other_error' else CodexThreadNotFound)('Codex app-server request failed: ' + error)
    client.start_thread.return_value = {'thread': {'id': 'restored-thread'}}
    registry = mock.Mock()
    registry.get.return_value = mock.Mock(account_id='one', socket_path=tmp_path / 'fake.sock')
    backend = CodexBackend(account_registry=registry, client_factory=lambda _: client)
    context = BackendContext(emit_event=lambda *_: None, cancellation_requested=lambda: False,
                             set_interrupt_target=lambda *_: None)
    with mock.patch('management_portal.execution.agent_data.data_store.get_agent_data_store', return_value=store):
        if failure not in {'missing_thread', 'missing_rollout', 'missing_source_rollout'}:
            with pytest.raises(CodexAppServerError):
                backend.execute(_invocation(request, session), context)
            assert not client.start_thread.called
            return
        result = backend.execute(_invocation(request, session), context)
    assert result.backend_session_id == 'restored-thread'
    assert result.output['forked_from_session_id'] == source_thread
    imports = [call for call in client.request.call_args_list if call.args[0] == 'thread/inject_items']
    assert len(imports) == 1
    assert imports[0].args[1]['threadId'] == 'restored-thread'
    assert 'inspect the code' in json.dumps(imports[0].args[1]['items'])
    assert not client.run_turn.called


@pytest.mark.parametrize('registered', [True, False])
def test_explicit_preserve_of_empty_thread_keeps_pending_agent_history(tmp_path, registered):
    """保留重启可恢复已知空线程，未交付的 Fork 历史仍留给首轮；未知源拒绝恢复"""
    from management_portal.execution.providers.codex_app_server_protocol import CodexThreadNotFound

    store = AgentDataStore()
    request = replace(_turn_request('resident_empty_fork'), operation='fork', prompt='',
                      metadata={'preserve_session_context': True})
    inherited = store.put_segment(segment_type='input', content='pending inherited fact')
    store.append_agent_segments(request.agent_id, [inherited], actor_ref=request.actor)
    if registered:
        store.ensure_provider_session(provider='codex', backend_route_id='zero',
                                      backend_session_id='empty-thread', agent_id=request.agent_id,
                                      actor_ref=request.actor)
    before = store.provider_context_snapshot(agent_id=request.agent_id)
    client = mock.Mock()
    client.fork_thread.side_effect = CodexThreadNotFound('no rollout found for thread id empty-thread')
    client.start_thread.return_value = {'thread': {'id': 'replacement-empty'}}
    registry = mock.Mock()
    registry.get.return_value = mock.Mock(account_id='zero', socket_path=tmp_path / 'fake.sock')
    backend = CodexBackend(account_registry=registry, client_factory=lambda _: client)
    context = BackendContext(emit_event=lambda *_: None, cancellation_requested=lambda: False,
                             set_interrupt_target=lambda *_: None)
    with mock.patch('management_portal.execution.agent_data.data_store.get_agent_data_store', return_value=store):
        if registered:
            result = backend.execute(_invocation(request, _runtime_session(request, 'empty-thread')), context)
            assert result.backend_session_id == 'replacement-empty'
            client.start_thread.assert_called_once()
        else:
            with pytest.raises(CodexThreadNotFound):
                backend.execute(_invocation(request, _runtime_session(request, 'empty-thread')), context)
            client.start_thread.assert_not_called()
    client.request.assert_not_called()
    client.run_turn.assert_not_called()
    assert store.provider_context_snapshot(agent_id=request.agent_id) == before
    assert before['segments'][0]['segment_id'] == inherited


def test_codex_backend_injects_frozen_fork_context_before_initial_compact(tmp_path):
    """首轮前需压缩的 Fork 先导入冻结的继承上下文再压缩"""
    store = AgentDataStore()
    inherited = store.put_segment(segment_type='input', content='frozen inherited context')
    request = replace(
        _turn_request('resident_compacted_child'),
        prompt='',
        operation='compact',
        metadata={
            'initial_context_policy': 'compact_before_first_turn',
            'fork_context_input': {'segments': [{'segment_id': inherited}]},
        },
    )
    session = _runtime_session(request, 'compacted-child-session')
    events = []
    client = mock.Mock()
    client.request.side_effect = lambda method, *_args, **_kwargs: events.append(method)
    client.compact_thread.side_effect = lambda *_args, **_kwargs: (
        events.append('thread/compact') or {'input_tokens': 7}
    )
    registry = mock.Mock()
    registry.get.return_value = mock.Mock(
        account_id='zero', socket_path=tmp_path / 'fake.sock',
    )
    registry.find_thread_rollout.return_value = None
    backend = CodexBackend(account_registry=registry, client_factory=lambda _: client)
    backend._record_new_compaction = mock.Mock(return_value=None)
    context = BackendContext(
        emit_event=lambda *_: None,
        cancellation_requested=lambda: False,
        set_interrupt_target=lambda *_: None,
    )
    with mock.patch(
        'management_portal.execution.providers.codex.history_delivery.get_agent_data_store',
        return_value=store,
    ):
        result = backend.execute(_invocation(request, session), context)

    assert result.output['operation'] == 'compact'
    assert events == ['thread/inject_items', 'thread/compact']
    imported = client.request.call_args_list[0]
    assert imported.args[1] == {
        'threadId': 'compacted-child-session',
        'items': [{'type': 'message', 'role': 'user', 'content': [
            {'type': 'input_text', 'text': 'frozen inherited context'},
        ]}],
    }


def test_automatic_import_starts_at_latest_compaction():
    store = AgentDataStore()
    old = store.put_segment(segment_type="input", content="superseded")
    checkpoint = {"type": "compaction", "encrypted_content": "checkpoint"}
    compact = store.put_segment(segment_type="compaction", content={"replacement_history": [checkpoint]},
                                content_type="application/json")
    new = store.put_segment(segment_type="input", content="current question")
    sent = []
    delivery = CodexHistoryDelivery(references=[{"segment_id": ref} for ref in [old, compact, new]],
                                   route_id="route", agent_id="child", actor="owner", execution_id="work",
                                   automatic=True, store=store, send=lambda _, items: sent.extend(items))
    delivery.initialize("fresh")
    assert len(sent) == 2 and sent[0] == checkpoint
    assert sent[1]["content"][0]["text"] == "current question"


def test_automatic_import_of_full_file_append_needs_no_remote_compaction():
    import json
    from management_portal.society_service.resident.context_evidence import project_context_evidence

    store = AgentDataStore()
    old = "previous line\n" * 20000
    args = {"file_path": "notes", "old_string": old, "new_string": old + "new line\n"}
    content = {"tool_name": "edit", "call_id": "append", "input": args, "result": "ok"}
    sid = store.put_segment(segment_type="tool", content=content, content_type="application/json")
    store.append_agent_segments("child", [sid], actor_ref="owner")
    refs = [{"segment_id": sid}]
    sent = []
    delivery = CodexHistoryDelivery(references=refs, route_id="route", agent_id="child",
        actor="owner", execution_id="first", context_window_tokens=2000, automatic=True,
        send=lambda _, items: sent.append(items), store=store)
    delivery.initialize("thread")
    delivery.initialize("thread")
    (call, output), = sent
    projected = json.loads(call["arguments"])
    assert projected["file_path"] == "notes"
    assert projected == args
    assert call["call_id"] == output["call_id"] == "append"
    assert store.fork_context_segments(refs)[0]["content"] == content
    evidence = project_context_evidence(store.context_evidence_snapshot("child"))
    assert evidence["fork_deliveries"] and all(row["matches_recorded_digest"] for row in evidence["fork_deliveries"])
