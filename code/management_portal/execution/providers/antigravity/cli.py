"""Portal session setup for Antigravity CLI 1.5.18 (agy acp).

CLI contract: https://antigravity.google/docs/cli/acp/
Provider-specific extensions must be advertised by the selected executable.
"""
import hashlib
import os
from pathlib import Path

from management_common.file.permissions import atomic_write_private_bytes

from .workspace import additional_directories
from ...backend_contracts import full_system_context


PORTAL_AGENT = "portal-tools-only"


def policy_marker(account_root, session_id):
    return account_root / "portal-only-sessions" / hashlib.sha256(session_id.encode()).hexdigest()


def session_marker(account_root, session_id):
    return account_root / "cli-1518-sessions" / hashlib.sha256(session_id.encode()).hexdigest()


def _workspace_digest(cwd):
    return hashlib.sha256(os.fsencode(os.path.normcase(os.path.abspath(cwd)))).hexdigest()


def record_session(account_root, session_id, version, *, cwd):
    workspace = _workspace_digest(cwd) if cwd else ""
    atomic_write_private_bytes(session_marker(account_root, session_id), f"{version}\n{workspace}\n".encode())


def needs_new_session(gemini_home, account_root, session_id, portal_only, *, cwd=None):
    if not session_id or Path(session_id).name != session_id or session_id in {".", ".."}:
        raise ValueError("Invalid Antigravity session ID")
    database = Path(gemini_home) / "antigravity-acp" / "conversations" / f"{session_id}.db"
    try:
        _, _, workspace = session_marker(account_root, session_id).read_text().strip().partition("\n")
    except FileNotFoundError:
        return True
    if not database.is_file() or policy_marker(account_root, session_id).is_file() != portal_only:
        return True
    # Previous marker versions carry no native cwd. Preserve those sessions.
    # A recorded mismatch needs a new session because ACP can retain the old
    # shell directory even when load/resume is called with the current cwd.
    return bool(not portal_only and cwd and workspace and workspace != _workspace_digest(cwd))


def write_portal_agent(cwd):
    agents = Path(cwd) / ".agents" / "agents"
    path = agents / f"{PORTAL_AGENT}.md"
    content = (
        "---\nname: portal-tools-only\ndescription: Use Portal tools for this conversation\n"
        "mainAgent: true\nsubagent: false\ntools: []\n---\n"
        "Use the tools supplied by Portal for this session.\n"
    ).encode()
    if not path.is_file() or path.read_bytes() != content:
        atomic_write_private_bytes(path, content)


def is_offered_portal_call(call, offered):
    # 1.5.18 reports either the qualified component name or its MCP dispatcher.
    if call.get("kind") == "other" and call.get("name") in {f"mcp_portal_{name}" for name in offered}:
        return True
    args = call.get("args")
    return (call.get("name") == "call_mcp_tool" and isinstance(args, dict)
            and args.get("ServerName") == "portal" and args.get("ToolName") in offered)


def open_session(client, invocation, capabilities, servers, session_id, *, cwd, portal_only):
    """Build the agy acp request from its initialize response."""
    params = {"cwd": cwd, "mcpServers": servers}
    context = full_system_context(invocation)
    extensions = (capabilities.get("_meta") or {}).get("antigravity") or {}
    if context:
        if (extensions.get("systemPrompt") or {}).get("append") is not True:
            raise RuntimeError("Antigravity CLI did not advertise Portal system instructions")
        params["_meta"] = {"antigravity": {"systemPrompt": {"append": context}}}
    full_access = invocation.request.runtime_options.get("full_access") is True
    roots = [] if portal_only else additional_directories(invocation.request, full_access=full_access)
    if roots:
        if "additionalDirectories" not in (capabilities.get("sessionCapabilities") or {}):
            raise RuntimeError("Antigravity CLI did not advertise additional workspace directories")
        params["additionalDirectories"] = roots
    if session_id:
        params["sessionId"] = session_id
    # agy acp uses the selected account's cached login.
    if not session_id:
        return client.call("session/new", params)
    from ..session_features import session_features_enabled
    resume = session_features_enabled("antigravity") and "resume" in (capabilities.get("sessionCapabilities") or {})
    # Compaction discovers /compact in the replayed command list.
    method = "session/resume" if resume and invocation.request.operation != "compact" else "session/load"
    return client.call(method, params)


def configure_session(client, session_id, session, model, mode="default"):
    config = {item.get("category"): item for item in session.get("configOptions", [])}
    for category, value in (("model", model), ("mode", mode)):
        option = config.get(category)
        if not option or not option.get("id"):
            raise RuntimeError(f"Antigravity CLI did not advertise the {category} option")
        if option.get("currentValue") != value:
            client.call("session/set_config_option", {"sessionId": session_id, "configId": option["id"], "value": value})
