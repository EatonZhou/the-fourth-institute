"""Shared test fixtures for model api bridge."""

from __future__ import annotations
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import pytest
from management_portal.execution.providers import model_api_wire as wire


def _reply(protocol, tool, name="read_file", arguments=None, reasoning=False):
    arguments = arguments or {"path": "hello.txt"}
    encoded = json.dumps(arguments)
    if protocol == wire.RESPONSES:
        output = ([{"type": "function_call", "id": "fc-1", "call_id": "call-1", "name": name, "arguments": encoded}]
                  if tool else [{"type": "message", "id": "msg-1", "role": "assistant", "content": [{"type": "output_text", "text": "读取成功"}]}])
        if reasoning:
            output.insert(0, {"type": "reasoning", "id": "rs-1", "summary": [{"type": "summary_text", "text": "Read the local file."}],
                              "encrypted_content": "opaque-upstream-reasoning"})
        return {"id": "resp-1", "object": "response", "status": "completed", "model": "test-model", "output": output,
                "usage": {"input_tokens": 21, "output_tokens": 7, "input_tokens_details": {"cached_tokens": 3}}}
    if protocol == wire.MESSAGES:
        return {"id": "msg-1", "type": "message", "role": "assistant", "model": "test-model",
                "content": ([{"type": "tool_use", "id": "call-1", "name": name, "input": arguments}]
                            if tool else [{"type": "text", "text": "读取成功"}]), "stop_reason": "tool_use" if tool else "end_turn",
                "usage": {"input_tokens": 18, "output_tokens": 7, "cache_read_input_tokens": 3}}
    return {"id": "chat-1", "object": "chat.completion", "model": "test-model", "choices": [{"index": 0,
            "message": {"role": "assistant", "content": None if tool else "读取成功", **({"tool_calls": [{"id": "call-1", "type": "function",
              "function": {"name": name, "arguments": encoded}}]} if tool else {})},
            "finish_reason": "tool_calls" if tool else "stop"}],
            "usage": {"prompt_tokens": 21, "completion_tokens": 7, "prompt_tokens_details": {"cached_tokens": 3}}}


def _events(protocol, tool, name="read_file", arguments=None, reasoning=False):
    reply = _reply(protocol, tool, name, arguments, reasoning)
    arguments = json.dumps(arguments or {"path": "hello.txt"})
    if protocol == wire.RESPONSES:
        yield {"type": "response.created", "response": {"id": "resp-1", "model": "test-model"}}
        for index, item in enumerate(reply["output"]):
            if item["type"] == "function_call":
                yield {"type": "response.output_item.added", "output_index": index, "item": {**item, "arguments": ""}}
                for args in [arguments[:8], arguments[8:]]:
                    yield {"type": "response.function_call_arguments.delta", "output_index": index, "delta": args}
            elif item["type"] == "message":
                for text in ["读取", "成功"]:
                    yield {"type": "response.output_text.delta", "output_index": index, "content_index": 0, "delta": text}
            yield {"type": "response.output_item.done", "output_index": index, "item": item}
        yield {"type": "response.completed", "response": reply}
    elif protocol == wire.MESSAGES:
        yield {"type": "message_start", "message": {**reply, "content": [], "stop_reason": None}}
        part = reply["content"][0]
        yield {"type": "content_block_start", "index": 0, "content_block": {**part, **({"input": {}} if tool else {"text": ""})}}
        for delta in ([{"type": "input_json_delta", "partial_json": arguments[:8]}, {"type": "input_json_delta", "partial_json": arguments[8:]}]
                      if tool else [{"type": "text_delta", "text": "读取"}, {"type": "text_delta", "text": "成功"}]):
            yield {"type": "content_block_delta", "index": 0, "delta": delta}
        yield {"type": "content_block_stop", "index": 0}
        yield {"type": "message_delta", "delta": {"stop_reason": reply["stop_reason"]}, "usage": {"output_tokens": 7}}
        yield {"type": "message_stop"}
    else:
        for delta in ([{"tool_calls": [{"index": 0, "id": "call-1", "type": "function", "function": {"name": name, "arguments": arguments[:8]}}]},
                       {"tool_calls": [{"index": 0, "function": {"arguments": arguments[8:]}}]}]
                      if tool else [{"content": "读取"}, {"content": "成功"}]):
            yield {"id": "chat-1", "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}
        yield {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if tool else "stop"}]}
        yield {"choices": [], "usage": reply["usage"]}


@pytest.fixture
def endpoint(tmp_path):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.server.requests.append((self.path, payload, dict(self.headers)))
            status = self.server.status
            self.send_response(status)
            self.send_header("Content-Type", "application/json" if self.server.json else "text/event-stream")
            self.end_headers()
            if status != 200:
                self.wfile.write(b'{"error":"sk-upstream-secret must not be echoed"}')
                return
            if server.pause:
                self.wfile.write(b'data: {"type":"response.created","response":{"id":"r"}}\n\n')
                self.wfile.flush()
                self.connection.settimeout(8)
                if self.connection.recv(1) == b"":
                    server.disconnected.set()
                return
            protocol = self.server.protocol
            has_result = (any(i.get("type") == "function_call_output" for i in payload.get("input", [])) if protocol == wire.RESPONSES else
                          any(m.get("role") == "tool" or any(isinstance(b, dict) and b.get("type") == "tool_result" for b in m.get("content") or [])
                              for m in payload.get("messages", [])))
            if self.server.json:
                self.wfile.write(json.dumps(_reply(protocol, not has_result, server.tool_name, server.tool_arguments, server.reasoning)).encode())
            else:
                for event in _events(protocol, not has_result, server.tool_name, server.tool_arguments, server.reasoning):
                    self.wfile.write(("data: " + json.dumps(event, ensure_ascii=False) + "\n\n").encode())
                    self.wfile.flush()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    server.requests, server.protocol, server.json, server.status = [], wire.RESPONSES, False, 200
    server.tool_name, server.tool_arguments = "read_file", None
    server.reasoning = False
    server.pause, server.disconnected = False, threading.Event()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    secret = tmp_path / "upstream.key"
    secret.write_text("sk-upstream-secret")
    entry = {"id": "upstream", "kind": wire.RESPONSES, "base_url": f"http://127.0.0.1:{server.server_port}/v1",
             "default_model": "test-model", "api_key_file": str(secret), "default_headers": {"X-Team": "lab"}}
    try:
        yield server, entry
    finally:
        server.shutdown()
        server.server_close()
