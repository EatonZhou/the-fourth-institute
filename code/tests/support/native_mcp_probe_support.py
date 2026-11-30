"""Local model and installed binary helpers for the native MCP design probes."""
from contextlib import contextmanager
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading


REQUIRED_PROVIDER_BINARIES = {
    "codex": "codex_binary",
    "claude": "claude_binary",
    "opencode": "opencode_binary",
    "dsh": "dsh_runtime",
}


def required_provider_entry(paths, provider):
    key = REQUIRED_PROVIDER_BINARIES[provider]
    installed = paths[key]
    required = installed / "bridge.mjs" if installed and provider == "dsh" else installed
    assert required and Path(required).is_file(), f"G0 requires the installed {provider} entry"
    if provider != "dsh":
        assert os.access(required, os.X_OK), f"G0 requires an executable {provider} entry"
    return installed


@contextmanager
def anthropic_tool_model(tool_name, value):
    """Serve one synthetic tool turn and one terminal answer over Anthropic SSE."""
    records = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if not self.path.startswith("/v1/messages"):
                self.send_error(404)
                return
            records.append(request)
            if self.path.split("?", 1)[0].endswith("/count_tokens"):
                payload = b'{"input_tokens":20}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
            else:
                answered = tool_name is None or any(isinstance(message.get("content"), list)
                               and any(block.get("type") == "tool_result" for block in message["content"])
                               for message in request.get("messages", ()))
                block = ({"type": "text", "text": ""} if answered else
                         {"type": "tool_use", "id": "toolu_native_fixture", "name": tool_name, "input": {}})
                events = [
                    {"type": "message_start", "message": {"id": f"msg_fixture_{len(records)}",
                     "type": "message", "role": "assistant", "model": request["model"], "content": [],
                     "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 20, "output_tokens": 0}}},
                    {"type": "content_block_start", "index": 0, "content_block": block},
                ]
                if answered:
                    events.append({"type": "content_block_delta", "index": 0, "delta": {
                        "type": "text_delta", "text": "NATIVE_MCP_OK"}})
                else:
                    events.append({"type": "content_block_delta", "index": 0, "delta": {
                        "type": "input_json_delta", "partial_json": json.dumps({"value": value})}})
                events.extend([
                    {"type": "content_block_stop", "index": 0},
                    {"type": "message_delta", "delta": {"stop_reason": "end_turn" if answered else "tool_use",
                     "stop_sequence": None}, "usage": {"output_tokens": 10}},
                    {"type": "message_stop"},
                ])
                payload = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", records
        finally:
            server.shutdown()
            worker.join()
