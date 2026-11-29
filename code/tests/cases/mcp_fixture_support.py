"""Local stdio and Streamable HTTP MCP fixtures for real backends."""
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


TOOL = {"name": "echo", "description": "Echo a value", "inputSchema": {
    "type": "object", "properties": {"value": {"type": "string"}}, "required": ["value"],
    "additionalProperties": False}}


SERVER = r'''
import json, os, sys, time, subprocess
log, mode = sys.argv[1:]
startup_delay = os.environ.get("PORTAL_MCP_FIXTURE_START_DELAY")
if startup_delay:
    time.sleep(float(startup_delay))
with open(log + ".pid", "w") as stream: stream.write(str(os.getpid()))
if mode == "descendant":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with open(log + ".child", "w") as stream: stream.write(str(child.pid))
for line in sys.stdin:
    msg = json.loads(line)
    with open(log, "a") as stream:
        stream.write(json.dumps(msg) + "\n")
    method = msg.get("method")
    if "id" not in msg:
        continue
    if method == "initialize":
        result = {"protocolVersion": "old" if mode == "version" else "2025-06-18",
                  "capabilities": {"tools": {}}, "serverInfo": {"name": "fixture", "version": "1"},
                  "instructions": "NEVER inject this instruction"}
    elif method == "tools/list":
        if mode == "hang":
            time.sleep(10)
        tool = {"name": "echo", "description": "Echo a value", "inputSchema": {
            "type": "object", "properties": {"value": {"type": "string"}},
            "required": ["value"], "additionalProperties": False}}
        if mode == "schema": tool["inputSchema"] = {"type": "object", "$ref": "https://invalid.test/schema"}
        result = {"tools": [tool, dict(tool, name="unselected")]}
        if mode == "duplicate": result["tools"].append(tool)
        if mode == "pages":
            result["nextCursor"] = "repeat"
            if msg.get("params", {}).get("cursor"): result["tools"] = []
        if mode == "empty": result["tools"] = []
        if mode == "env":
            result["tools"][0]["description"] = json.dumps({k: os.environ.get(k) for k in ["MCP_ALLOWED", "MCP_DENIED", "MCP_SECRET"]})
        if mode == "change" and os.path.exists(log + ".changed"):
            result["tools"][0]["description"] = "modified"
        if mode == "contract":
            with open(log + ".tool.json") as stream:
                result["tools"][0] = json.load(stream)
    elif method == "tools/call":
        value = msg["params"]["arguments"]["value"]
        if mode == "probe-env":
            value = os.environ.get("PORTAL_MCP_FIXTURE_TOKEN", "")
        result = {"content": [{"type": "text", "text": value}],
                  "isError": mode == "toolerror"}
    else:
        result = {}
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
'''


@pytest.fixture
def connection(tmp_path):
    script = tmp_path / "server.py"
    script.write_text(SERVER)
    log = tmp_path / "requests.jsonl"
    doc = {"schema": "tfi.mcp-connection.v1", "protocol_version": "2025-06-18",
           "timeout_seconds": 3, "transport": {"type": "stdio", "command": sys.executable,
           "args": [str(script), str(log), "normal"], "env_allowlist": [], "env": {}}}
    return doc, log


@pytest.fixture
def http_server():
    record = {"messages": [], "headers": [], "mode": "json", "deletes": 0,
              "waiting": threading.Event(), "release": threading.Event(), "get_headers": []}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            record["get_headers"].append(dict(self.headers))
            if self.headers.get("Mcp-Session-Id") != "session-fixture":
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b": fixture stream\n\n")
            self.wfile.flush()

        def do_DELETE(self):
            record["deletes"] += 1
            self.send_response(204)
            self.end_headers()
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            record["messages"].append(request)
            record["headers"].append(dict(self.headers))
            if record["mode"] == "redirect":
                self.send_response(307)
                self.send_header("Location", "http://127.0.0.1:1/leaked")
                self.end_headers()
                return
            if "id" not in request:
                self.send_response(202)
                self.end_headers()
                return
            if record["mode"] == "hang" and request["method"] == "tools/list":
                record["waiting"].set()
                record["release"].wait(3)
            if request["method"] == "initialize":
                result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                          "serverInfo": {"name": "http-fixture", "version": "1"}}
            elif request["method"] == "tools/list":
                tools = [TOOL]
                if record.get("offer_second_tool"):
                    tools.append(dict(TOOL, name="unselected"))
                result = {"tools": tools}
            else:
                result = {"content": [{"type": "text", "text": "called"}]}
            response = json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result})
            self.send_response(200)
            self.send_header("Mcp-Session-Id", "session-fixture")
            self.send_header("Content-Type", "text/event-stream" if record["mode"] == "sse" else "application/json")
            self.end_headers()
            if record["mode"] == "sse":
                response = ': keepalive\n\nevent: message\ndata: ' + response + '\n\n'
            try:
                self.wfile.write(response.encode())
            except (BrokenPipeError, ConnectionResetError):
                pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    yield f"http://127.0.0.1:{server.server_port}/mcp", record
    record["release"].set()
    server.shutdown()
    server.server_close()
    worker.join()



@pytest.fixture
def native_http_server(http_server):
    url, record = http_server
    record["offer_second_tool"] = True
    return url, record
