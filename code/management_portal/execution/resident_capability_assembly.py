"""Freeze Resident-selected tools and enforce revocation at their call boundary.

The durable Execution request owns desired configuration; the existing recovery
checkpoint owns the assembly. Provider-native catalogs we cannot observe remain
unknown. Neither discovery nor missing historical registration replaces sessions.
"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
import logging
from typing import Any

from .harness import capabilities_of


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def current_selection(resident_id: str, execution_id: str) -> dict:
    """Read authoritative desired state as the executing Resident, not the model."""
    from .harness_isa_tool import run_instruction
    receipt = run_instruction(resident_id, {
        "instruction": "GetResidentSettings", "arguments": {"resident_id": resident_id},
    }, execution_id=execution_id)
    if receipt.get("status") != "committed":
        raise RuntimeError("Cannot confirm current Resident capability selection")
    return dict((receipt.get("result", {}).get("settings") or {}).get("capability_config") or {})


def _enabled(config: dict, tool: Any) -> bool:
    connection = str(getattr(tool, "connection_ref", "") or "")
    if connection:
        if connection.startswith("tool_"):
            return any(item["ref"] == connection and item.get("enabled", True)
                       and tool.local_name in item.get("capabilities", [])
                       for item in config.get("tools", []))
        for item in config.get("mcp", []):
            if item["ref"] == connection:
                return item.get("enabled", True) and getattr(tool, "local_name", "") in item.get("tools", [])
        # Removing a selected connection revokes access immediately.
        return False
    ref = str(getattr(tool, "capability_ref", "") or f"portal:{tool.name}")
    for item in config.get("tools", []):
        if item["ref"] == ref:
            return item.get("enabled", True)
    return not ref.startswith(("application:", "tool_"))  # Legacy built-ins retain their default.


def _guard(tool: Any, resident_id: str, execution_id: str, selected: bool, context: Any):
    def handler(arguments: dict) -> str:
        if context.is_cancelled():
            raise InterruptedError("Resident tool call cancelled")
        application = str(tool.capability_ref or '').startswith('application:')
        # Web rechecks an application's current registration at its execution
        # boundary. MCP and local built-ins have no such server admission.
        if not selected or (not application and not _enabled(current_selection(resident_id, execution_id), tool)):
            raise PermissionError(f"Resident capability disabled: {tool.capability_ref or tool.name}")
        reference = tool.capability_ref or f"portal:{tool.name}"
        context.emit("resident_capability_call", {"ref": reference, "delivery": "observed_call", "result": "running"})
        try:
            result = tool.handler(arguments)
        except Exception as exc:
            context.emit("resident_capability_call", {"ref": reference, "result": "failed", "error_type": type(exc).__name__})
            raise
        # Returned JSON may itself contain a business rejection or unknown result.
        context.emit("resident_capability_call", {"ref": reference, "result": "returned"})
        return result
    return replace(tool, handler=handler, expose_schema=bool(selected and tool.expose_schema))


def _contract_changes(saved: list[dict], current: list[dict]) -> list[dict]:
    """Tools added, removed or redefined since the snapshot, by alias."""
    def comparable(tool: dict) -> dict:
        return {key: value for key, value in tool.items() if key != "application"}
    before = {tool["alias"]: comparable(tool) for tool in saved}
    after = {tool["alias"]: comparable(tool) for tool in current}
    return [{"ref": (after.get(alias) or before[alias])["ref"], "alias": alias,
             "change": "added" if alias not in before else "removed" if alias not in after else "changed"}
            for alias in sorted(before.keys() | after.keys()) if before.get(alias) != after.get(alias)]


def prepare(invocation: Any, context: Any) -> Any:
    request = invocation.request
    resident_id = str((request.metadata or {}).get("resident_id") or "")
    if request.operation not in {"turn", "generate", "create", "fork"} or not resident_id.startswith("resident_"):
        return invocation
    options = dict(request.runtime_options or {})
    config = dict((options.get("runtime_settings") or {}).get("capability_config") or {})
    saved = (invocation.recovery_checkpoint or {}).get("capability_assembly")
    from .provider_catalog import AGENT_PROVIDERS
    provider = AGENT_PROVIDERS.get(request.provider)
    fixed_session = bool(provider and provider.session_tools_fixed and invocation.session.backend_session_id)
    tools = list(invocation.harness_tools)
    observations: list[dict] = []
    application_dependencies = {}
    selected_applications = [item for item in config.get("tools", [])
                             if item["ref"].startswith("application:") and item.get("enabled", True)]
    selected_connections = [item for item in config.get("mcp", [])
                            if item.get("enabled", True) and item.get("tools")]
    supports_tools = "portal_tools" in capabilities_of(invocation)
    resource_selections = [item for item in config.get("tools", [])
                           if item["ref"].startswith("tool_") and item.get("enabled", True)]
    definitions = []
    if resource_selections:
        from .resident_tool_mounts import mount_record, read_tool
        for selection in resource_selections:
            ref = selection["ref"]
            try:
                record = read_tool(ref, resident_id)
                mounted = mount_record(record, selection.get("capabilities", []),
                                       invocation=invocation, context=context,
                                       expected_dependencies=saved.get("mcp_dependencies", {}) if saved is not None else None)
            except InterruptedError:
                raise
            except (KeyError, FileNotFoundError):
                observations.append({"ref": ref, "observation": "missing", "reason": "tool_missing"})
                continue
            except Exception:
                observations.append({"ref": ref, "observation": "unknown", "reason": "tool_unavailable"})
                continue
            definitions.extend(mounted.definitions)
            observations.extend(mounted.observations)
            application_dependencies.update(mounted.application_dependencies)
            for tool in mounted.tools:
                if tool.name != "hatg_instruction":
                    tools.append(tool)
    if supports_tools:
        if selected_applications:
            from .resident_application_tools import materialize
            attached, observed, dependencies = materialize(
                selected_applications, caller=resident_id, execution_id=request.execution_id)
            application_dependencies.update(dependencies)
            tools.extend(attached)
            observations.extend(observed)
        if saved is not None:
            accepted = saved.get("application_dependencies", {})
            changed = {ref for ref, declaration in application_dependencies.items()
                       if declaration != accepted.get(ref)}
            tools = [tool for tool in tools if tool.capability_ref not in changed]
            observations.extend({"ref": ref, "observation": "unknown", "reason": "recovery_tool_changed"}
                                for ref in sorted(changed))
        if selected_connections:
            from .resident_mcp import MCPError, materialize_mcp_tools
            for selection in selected_connections:
                try:
                    attached, observed = materialize_mcp_tools(
                        [selection], caller=resident_id, execution_id=request.execution_id,
                        is_cancelled=context.is_cancelled,
                        expected_dependencies=saved.get("mcp_dependencies", {}) if saved is not None else None)
                except MCPError as exc:
                    observations.append({"ref": selection["ref"], "observation": "unknown",
                                         "reason": exc.reason, "delivery": "not_sent"})
                    continue
                tools.extend(attached)
                observations.extend(observed)
    else:
        selections = [item for item in config.get("tools", [])
                      if item.get("enabled", True) and item not in resource_selections]
        observations.extend({"ref": item["ref"], "observation": "unknown",
                             "reason": "provider_tools_unsupported"}
                            for item in [*selections, *selected_connections])
        tools = []
    counts = Counter(tool.name for tool in tools)
    observations.extend({"ref": tool.capability_ref or f"portal:{tool.name}", "observation": "unknown",
                         "reason": "alias_collision"} for tool in tools if counts[tool.name] > 1)
    tools = [tool for tool in tools if counts[tool.name] == 1]
    refs = {tool.capability_ref or f"portal:{tool.name}" for tool in tools}
    refs.update(item["ref"] for item in observations)
    for item in config.get("tools", []):
        if item.get("enabled", True) and item["ref"] not in refs:
            observations.append({"ref": item["ref"], "observation": "missing", "reason": "tool_missing"})
    declarations = []
    guarded = []
    for tool in tools:
        enabled = _enabled(config, tool)
        selection = next((item for item in config.get("tools", [])
                          if item["ref"] == (tool.capability_ref or f"portal:{tool.name}")), None)
        if tool.connection_ref and not tool.connection_ref.startswith("tool_"):
            selection = next((item for item in config.get("mcp", []) if item["ref"] == tool.connection_ref), None)
        pending = fixed_session and tool.name not in invocation.available_harness_tool_names
        application = ("disabled" if not enabled else "pending_session" if pending and selection
                       else "unknown" if pending else "this_turn")
        schema = {"name": tool.name, "description": tool.description, "input_schema": tool.input_schema}
        declarations.append({"ref": tool.capability_ref or f"portal:{tool.name}", "alias": tool.name,
                             "contract_digest": digest(schema), "selected": enabled,
                             "expose_schema": bool(enabled and tool.expose_schema),
                             "observation": "found", "delivery": "not_sent", "application": application})
        guarded.append(_guard(tool, resident_id, request.execution_id, enabled, context))
    dependencies = {}
    for observation in observations:
        if observation.get("connection_digest") and observation.get("tool_digest"):
            dependency = dependencies.setdefault(observation["ref"], {
                "connection_digest": observation["connection_digest"], "tools": {}})
            dependency["tools"][observation["local_name"]] = observation["tool_digest"]
    snapshot = {"schema": "tfi.resident-assembly.v1", "resident_id": resident_id,
                "execution_id": request.execution_id, "provider": request.provider,
                "backend_session_id": str(invocation.session.backend_session_id or ""),
                "backend_route_id": str(invocation.session.backend_route_id or ""),
                "settings_revision": (options.get("resident_assembly") or {}).get("settings_revision", ""),
                "adapter": str(getattr(provider, "adapter", "") or "model_api"),
                "runtime_package": str(getattr(provider, "runtime_package", "") or ""),
                "selection_digest": digest(config), "tools": declarations,
                "observations": observations, "mcp_dependencies": dependencies,
                "application_dependencies": application_dependencies, "provider_managed": "unknown"}
    if definitions:
        snapshot["tool_definitions"] = definitions
    if saved is not None:
        # Only a changed Resident configuration fails recovery. A release that
        # restarts the Worker mid-turn may change Portal tool definitions (the
        # HATG tool lists every instruction); the turn continues on them and
        # the frozen snapshot stays the record of what was accepted.
        if (saved.get("execution_id") != request.execution_id or
                saved.get("selection_digest") != snapshot["selection_digest"]):
            raise ValueError("Resident capability configuration changed during execution recovery")
        changes = _contract_changes(saved.get("tools", []), declarations)
        if changes:
            context.emit("resident_capability_contract_changed", {"reason": "execution_recovery", "changes": changes})
        # Preserve the accepted definitions for the next recovery and retain this
        # attempt's evidence about the tools actually mounted.
        snapshot["mcp_dependencies"] = deepcopy(saved.get("mcp_dependencies", {}))
        snapshot["application_dependencies"] = deepcopy(saved.get("application_dependencies", {}))
        snapshot["tools"] = deepcopy(saved.get("tools", []))
    # Unlike best-effort telemetry, this checkpoint must survive acceptance.
    context.record_capability_assembly(deepcopy(snapshot))
    options["resident_assembly"] = {**dict(options.get("resident_assembly") or {}), **snapshot}
    context.emit("resident_capability_assembly", snapshot)
    return replace(invocation, request=replace(request, runtime_options=options),
                   harness_tools=tuple(guarded))


def require_offered_tools(invocation: Any, available_names: Any) -> None:
    """Report unavailable native offers without aborting the model turn."""
    if any(tool.expose_schema and tool.name not in available_names for tool in getattr(invocation, "harness_tools", ())):
        logging.getLogger(__name__).info("Provider omitted Resident tools from its catalog")


def observe_delivery(invocation: Any, context: Any, *, completed: bool,
                     available_names: Any = None) -> None:
    """Keep adapter transport evidence separate from configuration and business results."""
    assembly = invocation.request.runtime_options.get("resident_assembly") or {}
    if assembly.get("schema") != "tfi.resident-assembly.v1":
        return
    from .provider_catalog import AGENT_PROVIDERS
    provider = AGENT_PROVIDERS.get(invocation.request.provider)
    fixed = bool(provider and provider.session_tools_fixed and invocation.session.backend_session_id)
    for tool in assembly.get("tools", []):
        if not tool["expose_schema"]:
            continue
        # Use the adapter's final catalog, not the requested catalog. A normally
        # completed turn may have continued without optional Portal tools.
        context.emit("resident_capability_delivery", {
            "ref": tool["ref"], "alias": tool["alias"],
            "delivery": "sent" if (completed and not fixed and invocation.request.operation == "turn"
                                     and tool["alias"] in (available_names or ())
                                     and "portal_tools" in capabilities_of(invocation)) else "unknown",
            "acceptance": "unknown",
            **({"reason": "provider_omitted_tool"} if completed and available_names is not None
               and tool["alias"] not in available_names else {}),
            "evidence": ("adapter_tool_catalog" if completed and available_names is not None
                                                     else "adapter_returned" if completed else "adapter_failed"),
            "backend_session_id": str(invocation.session.backend_session_id or ""),
        })
