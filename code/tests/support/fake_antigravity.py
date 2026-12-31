"""A stdio ACP peer exercising real Portal framing, process lifetime and MCP calls."""
import json
import base64
import hashlib
import os
import re
from pathlib import Path
import sys
import threading
import time
from urllib.request import Request, urlopen

root = Path(os.environ["GEMINI_HOME"])
lock = threading.Lock()
session = {}
stop = threading.Event()
permission = threading.Event()
permission_result = {}


def send(value):
    with lock:
        print(json.dumps({"jsonrpc": "2.0", **value}), flush=True)


def update(sid, **value):
    send({"method": "session/update", "params": {"sessionId": sid, "update": value}})


def prompt(identifier, params):
    sid = params["sessionId"]
    text = params["prompt"][0]["text"]
    if text == "/usage":
        if os.environ.get("FAKE_USAGE_FAIL"):
            send({"id": identifier, "error": {"code": -32000, "message": "access_token=secret"}})
            return
        report_file = root / "quota_report.txt"
        report = report_file.read_text() if report_file.exists() else (
            "## Usage\n### Token Usage\n- Total: 23456\n### Quota Limits\n"
            "- **Gemini Models**\n  - **Five Hour Limit:** 73% remaining (resets Nov 01, 2026, 08:30 UTC)\n"
            "  - **Weekly Limit:** 91% remaining (resets Nov 06, 2026, 08:30 UTC)\n")
        update("unrelated-session", sessionUpdate="agent_message_chunk", content={"type": "text", "text": "wrong"})
        for part in (report[:25], report[25:]):
            update(sid, sessionUpdate="agent_message_chunk", content={"type": "text", "text": part})
        send({"id": identifier, "result": {"stopReason": "end_turn"}})
        return
    if text == "disconnect":
        os._exit(7)
    if text == "wait":
        stop.wait(10)
        send({"id": identifier, "result": {"stopReason": "cancelled"}})
        return
    if text == "permission" or text.startswith("permission-mcp"):
        tool_call = {}
        requested_sid = sid
        if text.startswith("permission-mcp"):
            tool_call = {"title": "Run mcp_portal_read_resource", "kind": "other", "name": "mcp_portal_read_resource"}
            if text == "permission-mcp-dispatch":
                tool_call = {"kind": "execute", "name": "call_mcp_tool",
                             "args": {"ServerName": "portal", "ToolName": "read_resource"}}
            elif text == "permission-mcp-other":
                tool_call["name"] = "mcp_other_read_resource"
            elif text == "permission-mcp-unoffered":
                tool_call["name"] = "mcp_portal_unoffered"
            elif text == "permission-mcp-title-only":
                tool_call.pop("name")
            elif text == "permission-mcp-wrong-session":
                requested_sid = "another-session"
        send({"id": "permission-1", "method": "session/request_permission", "params": {
            "sessionId": requested_sid, "toolCall": tool_call,
            "options": [{"kind": "allow_once", "optionId": "yes"}]}})
        permission.wait(5)
        text = permission_result.get("outcome", {}).get("outcome", "missing")
        if text == "cancelled":
            update(sid, sessionUpdate="agent_message_chunk", content={"type": "text", "text": text})
            send({"id": identifier, "result": {"stopReason": "end_turn"}})
            return
    if text in {"tool-only-end", "empty-end"}:
        if text == "tool-only-end":
            update(sid, sessionUpdate="agent_message_chunk", content={"type": "text", "text": "Checking."})
            update(sid, sessionUpdate="tool_call", toolCallId="first-tool", title="view_file", kind="read", status="completed")
        send({"id": identifier, "result": {"stopReason": "end_turn", "usage": {"inputTokens": 3}}})
        return
    if text == "progress-signals":
        steps = [{"title": "统计文件行数", "status": "in_progress"}, {"title": "核对行数", "status": "pending"}]
        update(sid, sessionUpdate="tool_call", toolCallId="steps", name="update_steps", kind="other",
               title="Run update_steps", status="in_progress", rawInput={"steps": steps})
        update(sid, sessionUpdate="tool_call_update", toolCallId="steps", status="completed")
        update(sid, sessionUpdate="agent_thought_chunk", content={"type": "text", "text": "private"})
        for call, summary in (("count", "统计文件行数"), ("check", "检查文件末行")):
            item = dict(toolCallId=call, name="run_command", kind="execute", title="wc -l sample.txt",
                        rawInput={"CommandLine": "wc -l sample.txt", "toolSummary": summary})
            update(sid, sessionUpdate="tool_call", status="in_progress", **item)
            update(sid, sessionUpdate="tool_call_update", status="completed", rawOutput="private result", **item)
        update(sid, sessionUpdate="plan", entries=[{"content": "核对行数", "status": "in_progress"}])
        update(sid, sessionUpdate="tool_call", toolCallId="late", name="run_command", kind="execute",
               title="wc -l sample.txt", status="pending")
        update(sid, sessionUpdate="tool_call_update", toolCallId="late", status="completed",
               rawInput={"CommandLine": "wc -l sample.txt", "toolSummary": "复核统计结果"})
        update(sid, sessionUpdate="tool_call", toolCallId="echo", name="run_command", kind="execute",
               title="echo sample", status="completed", rawInput={"CommandLine": "echo sample", "toolSummary": "echo sample"})
        update(sid, sessionUpdate="tool_call", toolCallId="other", name="mcp_other", kind="other",
               title="Run update_steps", status="completed", rawInput={"steps": steps, "toolSummary": "unrelated"})
        text = "2"
    if text == "separate-messages":
        for mid, delta in (("step-1", "核对"), ("step-1", "完成"), ("step-2", "共两行")):
            update(sid, sessionUpdate="agent_message_chunk", messageId=mid, content={"type": "text", "text": delta})
        send({"id": identifier, "result": {"stopReason": "end_turn"}})
        return
    if text in {"multi-step", "interleaved-answer"}:
        for part in ("Checking ", "a file."):
            update(sid, sessionUpdate="agent_message_chunk", content={"type": "text", "text": part})
        if text == "multi-step":
            text = "Final answer."
    if text == "file-edit":
        update(sid, sessionUpdate="tool_call", toolCallId="edit-1", title="replace_file_content", kind="edit",
               status="in_progress", rawInput={"TargetFile": "file.txt", "TargetContent": "old", "ReplacementContent": "new"})
        update(sid, sessionUpdate="tool_call_update", toolCallId="edit-1", status="completed", rawOutput="written")
    if text in {"parallel-tool-error", "parallel-tool-correction", "parallel-tool-empty-result"}:
        # ACP 1.4.5 flushes ALL open calls on one error, then re-announces
        # a still-running sibling and reports its actual result.
        command = dict(toolCallId="parallel-command", title="run_command", kind="execute",
                       status="in_progress", rawInput={"command": "printf parallel-ok"})
        update(sid, sessionUpdate="tool_call", toolCallId="parallel-error", title="search_portal_resource",
               kind="other", status="in_progress", rawInput={"query": "example"})
        update(sid, sessionUpdate="tool_call", **command)
        for call in ("parallel-error", "parallel-command"):
            update(sid, sessionUpdate="tool_call_update", toolCallId=call, status="failed",
                   rawOutput="Harness tool failed: missing address")
        if text == "parallel-tool-error":
            update(sid, sessionUpdate="tool_call", **command)
        result_fields = {"rawOutput": "parallel-ok"} if text != "parallel-tool-empty-result" else {"content": []}
        update(sid, sessionUpdate="tool_call_update", toolCallId="parallel-command", status="completed", **result_fields)
        # Further progress/replayed terminal updates cannot reopen a completed item.
        update(sid, sessionUpdate="tool_call", **command)
        update(sid, sessionUpdate="tool_call_update", toolCallId="parallel-command", status="completed",
               rawOutput="stale duplicate")
    for server in session.get("mcpServers", []):
        headers = {item["name"]: item["value"] for item in server["headers"]}
        headers["Content-Type"] = "application/json"
        def mcp(method, args):
            data = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": args}).encode()
            with urlopen(Request(server["url"], data=data, headers=headers), timeout=5) as response:
                return json.load(response)["result"]
        mcp("initialize", {})
        tools = mcp("tools/list", {})["tools"]
        if tools:
            attachment = re.search(r"\[file: ([^\]\r\n]+)\]", text)
            args = {"path": attachment[1]} if attachment else {"id": "resource-one"}
            result = mcp("tools/call", {"name": tools[0]["name"], "arguments": args})
            text += ":" + result["content"][0]["text"]
    for block in params["prompt"]:
        if block["type"] == "image":
            data = base64.b64decode(block["data"], validate=True)
            text += ":image:" + block["mimeType"] + ":" + hashlib.sha256(data).hexdigest()
    update(sid, sessionUpdate="tool_call", toolCallId="native-1", title="view_file", kind="read",
           status="in_progress", rawInput={"path": "file.txt"})
    if text == "interleaved-answer":
        update(sid, sessionUpdate="agent_message_chunk", content={"type": "text", "text": "Final "})
        text = "answer."
    update(sid, sessionUpdate="tool_call_update", toolCallId="native-1", status="completed", rawOutput="content")
    update(sid, sessionUpdate="usage_update", used=80, size=1000)
    update(sid, sessionUpdate="agent_message_chunk", content={"type": "text", "text": text})
    send({"id": identifier, "result": {"stopReason": "end_turn", "usage": {"inputTokens": 80, "outputTokens": 6, "totalTokens": 86}}})


for line in sys.stdin:
    message = json.loads(line)
    method, params = message.get("method"), message.get("params", {})
    if method is None:
        permission_result = message.get("result", {})
        permission.set()
        continue
    with (root / "requests.jsonl").open("a") as log:
        log.write(json.dumps({"method": method, "params": params}) + "\n")
    if method == "initialize":
        result = {"protocolVersion": 1, "agentInfo": {"version": "1.5.18"},
                  "agentCapabilities": {"sessionCapabilities": {"close": {}}, "loadSession": True, "mcpCapabilities": {"http": True},
                                        "promptCapabilities": {"image": not bool(os.environ.get("FAKE_NO_IMAGES"))}}}
        if os.environ.get("FAKE_ADDITIONAL_DIRECTORIES"):
            result["agentCapabilities"]["sessionCapabilities"]["additionalDirectories"] = {}
        result["agentCapabilities"]["_meta"] = {"antigravity": {"systemPrompt": {"append": True}}}
    elif method == "authenticate":
        if os.environ.get("FAKE_LOGIN") == "terminal":
            send({"id": message["id"], "error": {"code": -32603, "message": "Run `agy acp --login` in a terminal"}})
            continue
        if os.environ.get("FAKE_LOGIN"):
            print("https://accounts.google.com/o/oauth2/auth?state=s&redirect_uri=http%3A%2F%2Flocalhost%3A12345%2F", file=sys.stderr, flush=True)
            time.sleep(10)
        result = {}
    elif method in {"session/new", "session/load"}:
        session = params
        sid = params.get("sessionId", "google-session-1")
        if method == "session/load":
            update(sid, sessionUpdate="agent_message_chunk", content={"type": "text", "text": "old history"})
        result = {"sessionId": sid, "models": {"currentModelId": "gemini-test", "availableModels": [{"modelId": "gemini-test"}]}}
        result["configOptions"] = [
            {"id": "model", "category": "model", "currentValue": "gemini-test"},
            {"id": "mode", "category": "mode", "currentValue": "default"},
        ]
        if orchestrator := os.environ.get("FAKE_ORCHESTRATOR_MODEL"):
            result["models"]["availableModels"].append({"modelId": orchestrator, "name": "Orchestrator (Neon)"})
        if method == "session/load":
            result.pop("sessionId")  # LoadSessionResponse does not echo the ID.
            if os.environ.get('FAKE_EMPTY_LOAD'):
                result = {}
    elif method == "session/prompt":
        threading.Thread(target=prompt, args=(message["id"], params), daemon=True).start()
        continue
    elif method == "session/cancel":
        stop.set()
        continue
    else:
        result = {}
    send({"id": message["id"], "result": result})
    if method in {"session/new", "session/load"}:
        def advertise(session_id):
            time.sleep(.05)
            commands = [] if os.environ.get("FAKE_NO_USAGE") else [{"name": "usage"}]
            if os.environ.get("FAKE_COMPACT"):
                commands.append({"name": "compact"})
            update(session_id, sessionUpdate="available_commands_update", availableCommands=commands)
        threading.Thread(target=advertise, args=(sid,), daemon=True).start()
