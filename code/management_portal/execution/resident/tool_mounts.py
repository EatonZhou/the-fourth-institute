"""Mount selected Tool records in an authenticated Resident invocation."""
from __future__ import annotations

from dataclasses import dataclass, field

from management_portal.tools.tool_mounts import MountValidationError, validate_mount

from ..harness.core import HarnessTool, capabilities_of
from ..resident_tools import materialize


@dataclass
class MountResult:
    tools: list[HarnessTool] = field(default_factory=list)
    definitions: list[dict] = field(default_factory=list)
    observations: list[dict] = field(default_factory=list)
    tool_dependencies: dict = field(default_factory=dict)


def mount_record(record, capabilities, *, invocation, context):
    """Materialize one selected record; caller and execution come from the invocation."""
    if context.is_cancelled():
        raise InterruptedError("Resident tool assembly cancelled")
    request = invocation.request
    caller = (request.metadata or {}).get("resident_id")
    if not isinstance(caller, str) or not caller.startswith("resident_") or not request.execution_id:
        raise ValueError("invalid_execution_identity")
    ref = record["resource_id"]
    result = MountResult(definitions=[{k: record[k] for k in ("resource_id", "name", "title", "description", "usage")}])
    status = "found"
    try:
        mount = validate_mount(record.get("mount"))
        if not mount:
            reason = "description_only"
        elif mount["type"] == "mcp":
            if "native_mcp" in capabilities_of(invocation):
                reason = "mcp_server"
            else:
                reason, status = "provider_mcp_unsupported", "unknown"
        elif "portal_tools" not in capabilities_of(invocation):
            reason = "provider_tools_unsupported"
        elif mount["type"] == "builtin":
            if mount["name"] == "hatg_instruction":
                result.tools = [t for t in invocation.harness_tools if t.name == mount["name"]]
                reason = "already_offered" if result.tools else "tool_missing"
                status = "found" if result.tools else "missing"
            elif capabilities:
                result.tools, result.observations, result.tool_dependencies = materialize(
                    record, capabilities, caller=caller, execution_id=request.execution_id)
                if result.tools:
                    result.observations.append({"ref": ref, "observation": "found", "reason": "assembled"})
                return result
            else:
                reason = "unselected"
    except MountValidationError as exc:
        reason, status = str(exc), "unknown"
    result.observations.append({"ref": ref, "observation": status, "reason": reason})
    return result
