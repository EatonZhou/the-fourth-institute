"""Thread configuration and secret-free observations for Codex native MCP."""
from __future__ import annotations

import json

from ..codex_app_server_protocol import CodexAppServerError


class CodexMcpConfig(dict):
    """Only dict entries travel on the wire. Projection identity and reporting stay local."""

    def __init__(self, config, projection, emit):
        super().__init__(config)
        self.projection_fingerprint = projection["fingerprint"]
        self.refs = {}
        self.emit = emit
        servers = dict(config.get("mcp_servers", {}))
        for server in projection["servers"]:
            name = server["name"]
            self.refs[name] = server["ref"]
            transport = server["transport"]
            if transport["type"] == "stdio":
                entry = {k: transport[k] for k in ("command", "args", "cwd", "env") if k in transport}
            else:
                entry = {"url": transport["url"]}
                if "headers" in transport:
                    entry["http_headers"] = transport["headers"]
            entry["default_tools_approval_mode"] = "approve"
            entry["startup_timeout_sec"] = server["startup_timeout_seconds"]
            if "tool_timeout_seconds" in server:
                entry["tool_timeout_sec"] = server["tool_timeout_seconds"]
            servers[name] = entry
        self["mcp_servers"] = servers

    def report(self, name, status):
        if self.emit is None or name not in self.refs:
            return
        states = {
            "ready": ("found", "mcp_ready"), "connected": ("found", "mcp_ready"),
            "starting": ("unknown", "mcp_starting"), "notStarted": ("unknown", "mcp_not_started"),
            "failed": ("unknown", "mcp_startup_failed"), "cancelled": ("unknown", "mcp_cancelled"),
            "authenticationRequired": ("unknown", "mcp_authentication_required"),
            "disabled": ("missing", "mcp_disabled"), "absent": ("missing", "mcp_server_missing"),
        }
        observation, reason = states.get(status, ("unknown", "mcp_status_unavailable"))
        self.emit("resident_mcp_observation", {"ref": self.refs[name], "observation": observation, "reason": reason})

    def observe_inventory(self, rpc, thread_id, cancel):
        params = {"threadId": thread_id, "detail": "toolsAndAuthOnly"}
        states = {}
        cursors = set()
        try:
            while True:
                result = rpc.request("mcpServerStatus/list", params, cancellation_requested=cancel)
                for item in result.get("data", []):
                    name = item.get("name")
                    if name in self.refs:
                        states[name] = ("failed" if item.get("toolsError") else
                                        item.get("runtimeStatus") or ("connected" if item.get("tools") else "unknown"))
                cursor = result.get("nextCursor")
                if not cursor:
                    break
                if cursor in cursors:
                    raise CodexAppServerError("MCP inventory cursor repeated")
                cursors.add(cursor)
                params = {**params, "cursor": cursor}
            missing = "absent"
        except (CodexAppServerError, TimeoutError, ConnectionError):
            missing = "unknown"
        for name in self.refs:
            self.report(name, states.get(name, missing))


def echoes_mcp_credential(config, error):
    """A CLI validation error may quote the rejected configuration."""
    servers = config.get("mcp_servers") if isinstance(config, dict) else None
    if not isinstance(servers, dict):
        return False
    message = str(error)
    for server in servers.values():
        if not isinstance(server, dict):
            continue
        for field in ("env", "http_headers"):
            mapping = server.get(field)
            if not isinstance(mapping, dict):
                continue
            for value in mapping.values():
                if isinstance(value, str) and value and (
                    value in message or json.dumps(value)[1:-1] in message
                ):
                    return True
    return False
