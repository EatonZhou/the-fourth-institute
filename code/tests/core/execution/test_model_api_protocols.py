"""
:module: platform.core
"""
from types import SimpleNamespace

import pytest

from management_portal.execution.providers.model_api.api_protocols import ChatProtocol, protocol_adapter


@pytest.mark.parametrize('content, expected', [
    ('answer', 'answer'),
    ([{'type': 'text', 'text': 'answer'}], 'answer'),
    ({'unexpected': 'object'}, None),
    (None, None),
])
def test_chat_protocol_preserves_caller_extensions_and_requires_text(content, expected):
    """Chat 协议透传调用方的扩展参数，回复内容为空或不是文本时报错"""
    payloads = []

    def request(api_id, endpoint, payload, **kwargs):
        payloads.append(payload)
        return {'choices': [{'message': {'content': content}}]}

    adapter = ChatProtocol()
    parameters = {'provider_extension': {'enabled': True}}
    adapter.validate(parameters)
    args = (SimpleNamespace(request=request), {'id': 'api'}, 'model', [], parameters,
            10, 0, lambda: False, lambda report: None, lambda fn: fn())
    if expected is None:
        with pytest.raises(RuntimeError, match='empty completion'):
            adapter.execute(*args)
    else:
        assert adapter.execute(*args).content == expected
    assert payloads[0]['provider_extension'] == {'enabled': True}


@pytest.mark.parametrize('kind, endpoint', [('openai_responses', 'responses'), ('anthropic_messages', 'v1/messages')])
def test_direct_calls_use_the_registered_primary_protocol(kind, endpoint):
    calls = []
    def request(api_id, path, payload, **options):
        calls.append((path, payload, options))
        text = {'type': 'text' if kind == 'anthropic_messages' else 'output_text', 'text': 'answer'}
        return {'content': [text]} if kind == 'anthropic_messages' else {'output': [{'type': 'message', 'content': [text]}]}
    adapter = protocol_adapter(kind)
    args = (SimpleNamespace(request=request), {'id': 'api'}, 'model', [{'role': 'system', 'content': 'rules'}, {'role': 'user', 'content': 'hello'}],
            {'max_tokens': 123, 'reasoning_effort': 'high'}, 10, 0, lambda: False, lambda report: None, lambda fn: fn())
    assert adapter.execute(*args).content == 'answer'
    path, payload, options = calls[0]
    assert path == endpoint and options['protocol'] == kind and payload['stream'] is False
    assert payload.get('max_tokens', payload.get('max_output_tokens')) == 123
    assert 'rules' in str(payload)

def test_native_history_keeps_image_and_reasoning_or_fails_explicitly():
    """结构化图像和推理按原序送入 Responses，其他协议遇到不可表示字段时说明原因。"""
    messages = [{"type": "message", "role": "user", "content": [
        {"type": "input_image", "image_url": "data:image/png;base64,AA==", "detail": "high"}]},
        {"type": "reasoning", "encrypted_content": "opaque", "summary": []},
        {"role": "user", "content": "next"}]
    sent = []
    def request(api_id, path, payload, **options):
        sent.append(payload)
        return {"output": [{"type": "message", "content": [{"type": "output_text", "text": "ok"}]}]}
    args = (SimpleNamespace(request=request), {"id": "api"}, "model", messages, {},
            10, 0, lambda: False, lambda report: None, lambda call: call())
    assert protocol_adapter("openai_responses").execute(*args).content == "ok"
    assert sent[0]["input"] == messages
    with pytest.raises(ValueError, match="image detail"):
        protocol_adapter("anthropic_messages").execute(*args)
    with pytest.raises(ValueError, match="reasoning"):
        protocol_adapter("openai_compatible_chat").execute(*args)
    assert len(sent) == 1


def test_chat_replays_phased_assistant_history_in_order():
    from management_portal.execution.providers.codex.history import response_items_from_segments

    history = response_items_from_segments([
        {"segment_type": "model", "content": "checking", "metadata": {"phase": "commentary"}},
        {"segment_type": "model", "content": "done", "metadata": {"phase": "final_answer"}},
        {"segment_type": "input", "content": "continue"},
    ])
    calls = []

    def request(api_id, path, payload, **options):
        calls.append(payload["messages"])
        return {"choices": [{"message": {"content": "ok"}}]}

    def execute(messages):
        return ChatProtocol().execute(SimpleNamespace(request=request), {"id": "api"}, "model",
                                      messages, {}, 10, 0, lambda: False, lambda _: None, lambda fn: fn())

    assert execute(history).content == "ok"
    assert calls == [[
        {"role": "assistant", "content": [{"type": "text", "text": "checking"}]},
        {"role": "assistant", "content": [{"type": "text", "text": "done"}]},
        {"role": "user", "content": [{"type": "text", "text": "continue"}]},
    ]]
    assert [msg["phase"] for msg in history[:2]] == ["commentary", "final_answer"]
    for invalid in ({"phase": "unknown"}, {"role": "user"}, {"extra": 1}):
        with pytest.raises(ValueError, match="cannot preserve historical message"):
            execute([{**history[0], **invalid}])
    assert len(calls) == 1
