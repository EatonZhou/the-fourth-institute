"""Mount selected Tool records in an authenticated Resident invocation."""
from __future__ import annotations

from dataclasses import dataclass, field
import json

from management_portal.resources import get_resource_service
from management_portal.tool_mounts import MountValidationError, validate_mount

from .harness import HarnessTool, capabilities_of
from .resident_application_tools import materialize


@dataclass
class MountResult:
    tools: list[HarnessTool] = field(default_factory=list)
    definitions: list[dict] = field(default_factory=list)
    observations: list[dict] = field(default_factory=list)
    application_dependencies: dict = field(default_factory=dict)


def read_tool(ref, caller):
    content, _, _ = get_resource_service().read_content(ref, actor=caller)
    record = json.loads(content)
    if record.get("resource_id") != ref or record.get("resource_type") != "tool":
        raise ValueError("tool_identity_mismatch")
    return record


def mount_record(record, capabilities, *, invocation, context, expected_dependencies=None):
    """Materialize one selected record; caller and execution come from the invocation."""
    if context.is_cancelled():
        raise InterruptedError("Resident tool assembly cancelled")
    request = invocation.request
    caller = (request.metadata or {}).get("resident_id")
    if not isinstance(caller, str) or not caller.startswith("resident_") or not request.execution_id:
        raise ValueError("invalid_execution_identity")
    ref = record["resource_id"]
    result = MountResult(definitions=[{k: record[k] for k in ("resource_id", "title", "description", "usage")}])
    status = "found"
    try:
        mount = validate_mount(record.get("mount"))
        if not mount:
            reason = "description_only"
        elif "portal_tools" not in capabilities_of(invocation):
            reason = "provider_tools_unsupported"
        elif mount["type"] == "portal":
            if mount["name"] == "hatg_instruction":
                result.tools = [t for t in invocation.harness_tools if t.name == mount["name"]]
                reason = "already_offered" if result.tools else "tool_missing"
                status = "found" if result.tools else "missing"
            else:
                result.tools, result.observations, result.application_dependencies = materialize(
                    [{"ref": ref, "portal_name": mount["name"]}],
                    caller=caller, execution_id=request.execution_id)
                if result.tools:
                    result.observations.append({"ref": ref, "observation": "found", "reason": "assembled"})
                return result
        elif not capabilities:
            reason = "unselected"
        else:
            from .resident_mcp import MCPError, materialize_mcp_tools
            try:
                attached, observed = materialize_mcp_tools(
                    [{"ref": ref, "tools": capabilities}], caller=caller,
                    execution_id=request.execution_id, is_cancelled=context.is_cancelled,
                    expected_dependencies=expected_dependencies)
            except MCPError as exc:
                reason, status = exc.reason, exc.status
            else:
                result.tools = list(attached)
                result.observations = observed
                return result
    except MountValidationError as exc:
        reason, status = str(exc), "unknown"
    result.observations.append({"ref": ref, "observation": status, "reason": reason})
    return result
