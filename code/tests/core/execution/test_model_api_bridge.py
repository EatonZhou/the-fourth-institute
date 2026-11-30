"""Native harness protocol conversion keeps tools, history and credentials scoped.

:module: execution.providers
:importance: P1
"""
from __future__ import annotations

from tests.support.model_api_bridge_test_support import endpoint
import json
import http.client
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
import urllib.error
import urllib.request

import pytest

from management_portal.execution.providers import model_api_stream as stream, model_api_wire as wire
from management_portal.execution.providers.model_api_bridge import Bridge


def test_rejection_contract_terms_never_echo_provider_body_values():
    from management_portal.execution.providers.model_api_bridge import rejection_terms
    terms = rejection_terms(b'reasoning_content required; max_completion_tokens unsupported; thought_signature missing. private-user secret-token')
    assert terms == ['reasoning_content', 'required', 'max_completion_tokens', 'unsupported', 'thought_signature']


def test_converted_responses_identify_final_answers_and_tool_commentary():
    for with_tool in (False, True):
        writer = stream.Writer(wire.RESPONSES, 'test-model')
        list(writer.take('start', {}))
        list(writer.take('block', {'index': 0, 'block': {'type': 'text', 'text': 'answer'}}))
        if with_tool:
            list(writer.take('block', {'index': 1, 'block': {
                'type': 'tool_use', 'id': 'call-test', 'name': 'read', 'arguments': '{}'}}))
        events = list(writer.take('close', {'index': 0}))
        done = next(event['item'] for event in events if event['type'] == 'response.output_item.done')
        assert done['phase'] == ('commentary' if with_tool else 'final_answer')
        assert writer._response('completed')['output'][0]['id'] == done['id']


def test_chat_reasoning_survives_responses_history_and_tool_continuation():
    chunks = [
        {'id': 'chat-test', 'model': 'deepseek', 'choices': [{'delta': {'reasoning_content': 'inspect then read'}, 'finish_reason': None}]},
        {'choices': [{'delta': {'tool_calls': [{'index': 0, 'id': 'call-read', 'function': {'name': 'read', 'arguments': '{}'}}]}, 'finish_reason': 'tool_calls'}]},
    ]
    writer = stream.Writer(wire.RESPONSES, 'deepseek')
    for kind, value in stream.decode(chunks, wire.CHAT):
        list(writer.take(kind, value))
    history = writer.result['output'] + [{'type': 'function_call_output', 'call_id': 'call-read', 'output': 'file contents'}]
    converted = wire.encode(wire.request({'model': 'deepseek', 'input': history}, wire.RESPONSES), wire.CHAT)
    assistant = converted['messages'][0]
    assert assistant['role'] == 'assistant'
    assert assistant['reasoning_content'] == 'inspect then read'
    assert assistant['tool_calls'][0]['id'] == 'call-read'
    assert converted['messages'][1]['tool_call_id'] == 'call-read'


def test_responses_developer_instructions_keep_system_priority_in_chat():
    request = {'model': 'chat-model', 'input': [
        {'role': 'developer', 'content': 'Follow the tool policy'},
        {'role': 'user', 'content': 'Read a file'},
    ]}
    payload = wire.encode(wire.request(request, wire.RESPONSES), wire.CHAT)
    assert [message['role'] for message in payload['messages']] == ['system', 'user']
    assert payload['messages'][0]['content'][0]['text'] == 'Follow the tool policy'


@pytest.mark.parametrize('omit_index', [False, True])
def test_chat_tool_signatures_survive_persisted_responses_and_parallel_calls(omit_index):
    metadata = {'google': {'thought_signature': 'genuine-upstream-state'}}
    chunks = [
        {'choices': [{'delta': {'tool_calls': [
            {'index': 0, 'id': 'first', 'function': {'name': 'read', 'arguments': '{'}},
            {'index': 1, 'id': 'second', 'function': {'name': 'list', 'arguments': '{}'}}]}}]},
        {'choices': [{'delta': {'tool_calls': [
            {'index': 0, 'function': {'arguments': '}'}, 'extra_content': metadata}]}, 'finish_reason': 'tool_calls'}]},
    ]
    if omit_index:
        for chunk in chunks:
            for tool in chunk['choices'][0]['delta']['tool_calls']:
                index = tool.pop('index')
                tool['id'] = ('first', 'second')[index]
        chunks[-1]['choices'][0]['finish_reason'] = 'stop'
    writer = stream.Writer(wire.RESPONSES, 'gemini')
    for kind, value in stream.decode(chunks, wire.CHAT):
        list(writer.take(kind, value))
    # Serialize as a harness does, then decode without any live bridge/cache.
    output = json.loads(json.dumps(writer.result['output']))
    output += [{'type': 'function_call_output', 'call_id': cid, 'output': 'ok'} for cid in ('first', 'second')]
    converted = wire.encode(wire.request({'model': 'gemini', 'input': output}, wire.RESPONSES), wire.CHAT)
    calls = converted['messages'][0]['tool_calls']
    assert [call['id'] for call in calls] == ['first', 'second']
    assert calls[0]['extra_content'] == metadata
    assert 'extra_content' not in calls[1]
    assert [message['tool_call_id'] for message in converted['messages'][1:]] == ['first', 'second']


def test_indexless_tool_deltas_require_an_unambiguous_call():
    first = {'choices': [{'delta': {'tool_calls': [
        {'id': 'first', 'function': {'name': 'read', 'arguments': '{'}}]}}]}
    continuation = {'choices': [{'delta': {'tool_calls': [{'function': {'arguments': '}'}}]}, 'finish_reason': 'stop'}]}
    writer = stream.Writer(wire.RESPONSES, 'gemini')
    for event in stream.decode([first, continuation], wire.CHAT):
        list(writer.take(*event))
    assert writer.result['output'][0]['arguments'] == '{}'
    ambiguous = json.loads(json.dumps(first))
    ambiguous['choices'][0]['delta']['tool_calls'].append({'id': 'second', 'function': {'name': 'list', 'arguments': '{}'}})
    with pytest.raises(wire.WireError, match='unambiguous'):
        list(stream.decode([ambiguous, continuation], wire.CHAT))








def _post(bridge, payload, token=None, extra_headers=None):
    url = bridge.base_url + ({wire.MESSAGES: '/v1/messages', wire.RESPONSES: '/responses', wire.CHAT: '/chat/completions'}[bridge.target])
    request = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={
        "Authorization": "Bearer " + (bridge.token if token is None else token),
        "Content-Type": "application/json", **(extra_headers or {})})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10) as response:
        return (list(stream.sse(response)) if payload.get("stream") else json.load(response))


@pytest.mark.parametrize("protocol", [wire.CHAT, wire.MESSAGES])
def test_anonymous_upstream_keeps_configured_protocol_without_empty_auth(endpoint, protocol):
    from management_portal.execution.providers.model_api_bridge import connection, open_upstream

    server, entry = endpoint
    entry.pop("api_key_file")
    entry["kind"] = "openai_compatible_chat" if protocol == wire.CHAT else protocol
    if protocol == wire.MESSAGES:
        entry["protocols"] = {protocol: {"auth": "x-api-key"}}
    server.protocol, server.json = protocol, True
    assert connection(entry, protocol)[2] == ""
    with open_upstream(entry, protocol, {"model": "test-model", "messages": [], "stream": False}) as response:
        json.load(response)
    headers = server.requests[0][2]
    assert "Authorization" not in headers and "X-Api-Key" not in headers
    assert headers["X-Team"] == "lab"


@pytest.mark.parametrize("target,upstream", [(wire.MESSAGES, wire.RESPONSES), (wire.MESSAGES, wire.CHAT), (wire.RESPONSES, wire.MESSAGES)])
@pytest.mark.parametrize("as_json", [False, True])
def test_harness_tool_round_trip_uses_only_selected_protocol_and_credentials(endpoint, target, upstream, as_json):
    server, entry = endpoint
    server.protocol, server.json = upstream, as_json
    entry["kind"] = "openai_compatible_chat" if upstream == wire.CHAT else upstream
    if upstream == wire.MESSAGES:
        entry["protocols"] = {wire.MESSAGES: {"auth": "x-api-key"}}
    tools = [{"name": "read_file", "description": "read a local file", "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}]
    if target == wire.MESSAGES:
        payload = {"model": "test-model", "max_tokens": 8000, "stream": True, "system": "Be helpful",
                   "messages": [{"role": "user", "content": "Read hello.txt"}], "tools": tools, "output_config": {"effort": "high"}}
    else:
        payload = {"model": "test-model", "stream": True, "instructions": "Be helpful", "input": [{"role": "user", "content": "Read hello.txt"}],
                   "tools": [{"type": "function", "name": t["name"], "description": t["description"], "parameters": t["input_schema"]} for t in tools], "reasoning": {"effort": "high"}}
    with Bridge(lambda: entry, target) as bridge:
        events = _post(bridge, payload, extra_headers={"X-Team": "malicious-client", "Cookie": "private"})
        if target == wire.MESSAGES:
            call = next(e["content_block"] for e in events if e["type"] == "content_block_start")
            assert call["id"] == "call-1" and call["name"] == "read_file"
            arguments = "".join(e["delta"]["partial_json"] for e in events if e["type"] == "content_block_delta")
            assert json.loads(arguments) == {"path": "hello.txt"}
            assert events[-2]["delta"]["stop_reason"] == "tool_use"
            payload["messages"] += [{"role": "assistant", "content": [{**call, "input": json.loads(arguments)}]},
                                    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": call["id"], "content": "FILE_CONTENT"}]}]
        else:
            call = events[-1]["response"]["output"][0]
            assert (call["call_id"], call["name"], json.loads(call["arguments"])) == ("call-1", "read_file", {"path": "hello.txt"})
            assert events[-1]["type"] == "response.completed"
            payload["input"] += [call, {"type": "function_call_output", "call_id": call["call_id"], "output": "FILE_CONTENT"}]
        payload["stream"] = False
        final = _post(bridge, payload)
        content = final["content"] if target == wire.MESSAGES else final["output"][0]["content"]
        assert content[0]["text"] == "读取成功"
        assert final["usage"]["output_tokens"] == 7
        assert final["usage"]["input_tokens"] == (18 if target == wire.MESSAGES else 21)
    assert len(server.requests) == 2
    for path, body, headers in server.requests:
        assert path == {wire.RESPONSES: "/v1/responses", wire.CHAT: "/v1/chat/completions", wire.MESSAGES: "/v1/messages"}[upstream]
        assert body["model"] == "test-model" and body["stream"] is True
        assert headers["X-Team"] == "lab" and "Cookie" not in headers
        assert headers.get("X-Api-Key", headers.get("Authorization")) in ("sk-upstream-secret", "Bearer sk-upstream-secret")
        assert bridge.token not in str(headers)
    assert "FILE_CONTENT" in json.dumps(server.requests[1][1])


def test_adapter_rejects_disabled_api_wrong_auth_models_and_stateful_input_before_upstream(endpoint):
    server, entry = endpoint
    payload = {"model": "test-model", "messages": [{"role": "user", "content": "hello"}], "max_tokens": 20}
    with Bridge(lambda: entry, wire.MESSAGES) as bridge:
        for changed, token, status in [({}, "wrong", 401), ({"model": "other"}, None, 400), ({"messages": [{"role": "user", "content": [{"type": "document"}]}]}, None, 400)]:
            with pytest.raises(urllib.error.HTTPError) as error:
                _post(bridge, {**payload, **changed}, token=token)
            assert error.value.code == status
        entry["enabled"] = False
        with pytest.raises(urllib.error.HTTPError):
            _post(bridge, payload)
    assert server.requests == []
    with pytest.raises(wire.WireError, match="complete harness history"):
        wire.request({"model": "m", "previous_response_id": "resp-private"}, wire.RESPONSES)


@pytest.mark.parametrize("status", [401, 429, 500])
def test_upstream_failure_is_not_retried_or_echoed(endpoint, status):
    server, entry = endpoint
    server.status = status
    with Bridge(lambda: entry, wire.MESSAGES) as bridge:
        with pytest.raises(urllib.error.HTTPError) as error:
            _post(bridge, {"model": "test-model", "messages": [{"role": "user", "content": "hello"}], "max_tokens": 20})
        assert error.value.code == status and b"sk-upstream-secret" not in error.value.read()
    assert len(server.requests) == 1


def test_stream_eof_and_malformed_tool_arguments_never_report_success():
    writer = stream.Writer(wire.MESSAGES, "m")
    with pytest.raises(wire.WireError, match="completion event"):
        for event in stream.decode([{"type": "response.created", "response": {"id": "r"}}], wire.RESPONSES):
            list(writer.take(*event))
    assert writer.result is None
    list(writer.take("block", {"index": 0, "block": {"type": "tool_use", "id": "call", "name": "read", "arguments": "broken"}}))
    with pytest.raises(wire.WireError, match="invalid tool arguments"):
        list(writer.take("close", {"index": 0}))


def test_closing_the_harness_stream_closes_its_upstream_without_retry(endpoint):
    server, entry = endpoint
    server.pause = True
    with Bridge(lambda: entry, wire.MESSAGES) as bridge:
        connection = http.client.HTTPConnection("127.0.0.1", bridge.server.server_port, timeout=5)
        connection.request("POST", "/v1/messages", body=json.dumps({"model": "test-model", "max_tokens": 20, "stream": True,
            "messages": [{"role": "user", "content": "hello"}]}), headers={"Authorization": "Bearer " + bridge.token})
        response = connection.getresponse()
        assert response.status == 200 and b"message_start" in response.readline()
        response.close()
        connection.close()
        assert server.disconnected.wait(3), "Cancellation must release the upstream socket"
    assert len(server.requests) == 1


def test_custom_namespace_tools_images_and_opaque_thinking_survive_round_trip():
    source = {"model": "m", "input": [{"role": "user", "content": [{"type": "input_image", "image_url": "data:image/png;base64,aW1hZ2U="}]}],
              "tools": [{"type": "namespace", "name": "functions", "tools": [{"type": "function", "name": "read", "parameters": {"type": "object"}}]},
                        {"type": "custom", "name": "apply_patch", "format": {"type": "text"}}]}
    canonical = wire.request(source, wire.RESPONSES)
    anthropic = wire.encode(canonical, wire.MESSAGES)
    assert anthropic["tools"][0]["name"] == "functions__read"
    assert anthropic["messages"][0]["content"][0]["source"]["data"] == "aW1hZ2U="
    reply = {"id": "msg", "content": [{"type": "thinking", "thinking": "hmm", "signature": "real-anthropic-signature"},
                                        {"type": "tool_use", "id": "call", "name": "apply_patch", "input": {"input": "*** PATCH ***"}}],
             "stop_reason": "tool_use", "usage": {"input_tokens": 5, "output_tokens": 2}}
    writer = stream.Writer(wire.RESPONSES, "m", canonical["tool_map"])
    for event in stream.decode(stream.json_events(reply, wire.MESSAGES), wire.MESSAGES):
        list(writer.take(*event))
    output = writer.result["output"]
    assert output[1]["type"] == "custom_tool_call" and output[1]["input"] == "*** PATCH ***"
    restored = wire.encode(wire.request({**source, "input": [*source["input"], *output,
        {"type": "custom_tool_call_output", "call_id": "call", "output": "OK"}]}, wire.RESPONSES), wire.MESSAGES)
    assert restored["messages"][1]["content"][0] == reply["content"][0]
    assert restored["messages"][1]["content"][1]["input"] == {"input": "*** PATCH ***"}


@pytest.mark.parametrize("protocol", [wire.RESPONSES, wire.CHAT])
def test_empty_thinking_does_not_block_resuming_history_but_foreign_state_is_rejected(protocol):
    payload = {"model": "m", "messages": [
        {"role": "assistant", "content": [{"type": "thinking", "thinking": "", "signature": ""},
                                          {"type": "text", "text": "Previous answer"}]},
        {"role": "user", "content": "Continue"}]}
    canonical = wire.request(payload, wire.MESSAGES)
    assert canonical["messages"][0]["content"] == [{"type": "text", "text": "Previous answer"}]
    converted = wire.encode(canonical, protocol)
    assert "Previous answer" in json.dumps(converted) and "Continue" in json.dumps(converted)
    payload["messages"][0]["content"][0]["signature"] = "native-anthropic-state"
    with pytest.raises(wire.WireError, match="different upstream"):
        wire.encode(wire.request(payload, wire.MESSAGES), protocol)


def _instruction(handler, **arguments):
    return handler(SimpleNamespace(caller="alice", argument=lambda name, default=None: arguments.get(name, default),
                                   expected_version_for=lambda _: None))


@pytest.mark.skipif(not os.environ.get("PORTAL_CLAUDE_NATIVE_TEST_BINARY"), reason="Native Claude Code binary was not selected")
@pytest.mark.parametrize("protocol", [wire.RESPONSES, wire.CHAT])
@pytest.mark.parametrize("as_json", [False, True])
def test_real_claude_code_executes_a_local_tool_through_an_openai_only_api(endpoint, tmp_path, protocol, as_json):
    from management_portal.execution import isa
    from tests.support.claude_sdk_support import load_claude_module
    daemon = load_claude_module("claude_code_daemon")
    server, entry = endpoint
    server.protocol, server.tool_name = protocol, "Read"
    server.json, server.reasoning = as_json, protocol == wire.RESPONSES
    note = tmp_path / "hello.txt"
    note.write_text("NATIVE_HARNESS_FILE_MARKER")
    server.tool_arguments = {"file_path": str(note)}
    _instruction(isa.create_model_api, api_id="native_bridge", kind="openai_responses" if protocol == wire.RESPONSES else "openai_compatible_chat",
        base_url=entry["base_url"], default_model="test-model", secret_file=entry["api_key_file"])
    env, _ = daemon._provider_environment("native_bridge-claude")
    env.update({"HOME": str(tmp_path / "home"), "PATH": os.defpath, "CLAUDE_CONFIG_DIR": str(tmp_path / "config"),
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", **dict.fromkeys(daemon.GATEWAY_MODEL_VARIABLES, "test-model")})
    result = subprocess.run([os.environ["PORTAL_CLAUDE_NATIVE_TEST_BINARY"], "-p", "Read hello.txt and report its contents.",
        "--model", "test-model", "--output-format", "json", "--tools", "Read", "--allowedTools", "Read", "--max-turns", "3"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stderr[-2000:] + result.stdout[-2000:]
    assert "读取成功" in result.stdout
    assert any("NATIVE_HARNESS_FILE_MARKER" in json.dumps(body) for _, body, _ in server.requests), result.stdout[-2000:]
    if protocol == wire.RESPONSES:
        assert any(item.get("encrypted_content") == "opaque-upstream-reasoning"
                   for _, body, _ in server.requests for item in body.get("input", []))
    assert {path for path, _, _ in server.requests} == ({"/v1/responses"} if protocol == wire.RESPONSES else {"/v1/chat/completions"})
    from management_portal.execution.providers.model_api_bridge import close_bridges
    close_bridges()


@pytest.mark.skipif(not os.environ.get("PORTAL_CODEX_NATIVE_TEST_BINARIES"), reason="Native Codex binary was not selected")
def test_real_codex_app_server_executes_a_local_tool_through_an_anthropic_only_api(endpoint, tmp_path, monkeypatch):
    from management_portal.execution.providers.codex_app_server_client import CodexAppServerClient
    from management_portal.execution.providers.codex_app_server_host import run_host
    from management_portal.execution.accounts import hosting as account_hosting, login as account_login; from management_portal.execution import isa; from management_portal.execution.providers.codex import api_accounts as codex_api_accounts
    from management_portal.execution.accounts.registrations import registration
    from management_portal.execution.providers.codex.backend import CodexBackend
    server, entry = endpoint
    server.protocol = wire.MESSAGES
    server.tool_name, server.tool_arguments = "exec_command", {"cmd": "cat hello.txt", "max_output_tokens": 100}
    (tmp_path / "hello.txt").write_text("NATIVE_HARNESS_FILE_MARKER")
    binary = os.environ["PORTAL_CODEX_NATIVE_TEST_BINARIES"].split(os.pathsep)[0]
    monkeypatch.setattr(account_login, "provider_binary", lambda provider: binary)
    _instruction(isa.create_model_api, api_id="native_bridge", kind="anthropic_messages", base_url=entry["base_url"].removesuffix("/v1"),
        default_model="test-model", secret_file=entry["api_key_file"], protocols={wire.MESSAGES: {"auth": "x-api-key"}})
    row = registration("native_bridge-codex")
    codex_api_accounts.prepare(row)
    home = account_hosting.account_home("codex", row["account_id"])
    stop = threading.Event()
    outcome = []
    # Native Unix listeners have a short path limit, independent of pytest's temp root.
    with tempfile.TemporaryDirectory(prefix="tfi-cx-") as short, Bridge(lambda: {**entry, "kind": wire.MESSAGES}, wire.RESPONSES) as bridge:
        path = Path(short) / "cx.sock"
        def host():
            try:
                outcome.append(run_host(path, binary, home, stop, config_overrides=[
                    "model_providers.portal_api.base_url=" + json.dumps(bridge.base_url)], extra_env={"TFI_MODEL_BRIDGE_TOKEN": bridge.token}))
            except Exception as error:
                outcome.append(error)
        thread = threading.Thread(target=host, daemon=True)
        thread.start()
        client = CodexAppServerClient(path, request_timeout_seconds=10)
        try:
            deadline = time.monotonic() + 35
            while not path.exists() and not outcome and time.monotonic() < deadline:
                stop.wait(.05)
            assert path.exists(), outcome
            config = CodexBackend._thread_config({})
            session = client.start_thread({"cwd": str(tmp_path), "model": "test-model", "config": config,
                                           "approvalPolicy": "never", "sandbox": "danger-full-access"})["thread"]["id"]
            turn_deadline = time.monotonic() + 45
            result = client.run_turn(session, "Read hello.txt and report its contents.", cwd=str(tmp_path), model="test-model", config=config,
                                     cancellation_requested=lambda: time.monotonic() >= turn_deadline)
            assert "读取成功" in str(result)
        finally:
            client.close()
            stop.set()
            thread.join(10)
        assert not thread.is_alive() and outcome == [0], outcome
    assert any("NATIVE_HARNESS_FILE_MARKER" in json.dumps(body) for _, body, _ in server.requests)
    assert {path for path, _, _ in server.requests} == {"/v1/messages"}
