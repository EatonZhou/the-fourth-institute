"""The public subset of native MCP status. Provider error text can contain credentials."""
from __future__ import annotations

import re


_STATES = {
    "mcp_startup_ready": {"mcp_ready", "mcp_connected", "connected"},
    "mcp_startup_pending": {"mcp_starting", "mcp_not_started"},
    "mcp_startup_failed": {"startup_failed", "mcp_failed", "mcp_timeout", "mcp_cancelled",
                           "mcp_disabled", "mcp_authentication_required", "mcp_needs_auth", "mcp_server_missing"},
    "mcp_startup_unknown": {"mcp_status_unavailable", "mcp_unavailable"},
}
_PUBLIC = {alias: canonical for canonical, aliases in _STATES.items() for alias in aliases | {canonical}}
_ASSEMBLY_REASONS = {"credential_unavailable", "provider_mcp_unsupported", "name_ambiguous",
                     "invalid_connection", "tool_unavailable"}


def observation(data):
    if not isinstance(data, dict):
        return None
    ref = data.get("ref")
    if not isinstance(ref, str) or not re.fullmatch(r"tool_[0-9a-f]{12}", ref):
        return None
    status = data.get("observation")
    if status not in ("found", "missing", "unknown"):
        return None
    reason = data.get("reason")
    if not isinstance(reason, str):
        return None
    if reason not in _ASSEMBLY_REASONS:
        reason = _PUBLIC.get(reason)
    if reason is None:
        return None
    return {"ref": ref, "reason": reason, "observation": status}


def record(active, row):
    """Replace the last startup state for this server; preserve independent assembly diagnostics."""
    assembly = active.capability_assembly
    if assembly is None:
        return False
    previous = assembly.get("observations", [])
    if not any(item.get("ref") == row["ref"] for item in previous):
        return False
    rows = [item for item in previous if not (
        item.get("ref") == row["ref"] and (item.get("reason") == row["reason"]
        or row["reason"] in _STATES and item.get("reason") in _STATES)
    )]
    rows.append(row)
    if previous == rows:
        return False
    active.capability_assembly = {**assembly, "observations": rows}
    return True
