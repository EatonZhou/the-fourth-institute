"""Freeze Resident-selected tools and observe their authenticated calls.

The durable Execution request owns desired configuration; the existing recovery
checkpoint owns the assembly. Provider-native catalogs we cannot observe remain
unknown. Neither discovery nor missing historical registration replaces sessions.
"""
from __future__ import annotations

from management_common.canonical_json import canonical_json_digest
from collections import Counter
from copy import deepcopy
from dataclasses import replace
import logging
from typing import Any

from management_portal.resources import tool_store

from ..harness.core import capabilities_of

LOGGER = logging.getLogger(__name__)


def digest(value: Any) -> str:
    return canonical_json_digest(value, allow_nan=False)


def _guard(tool: Any, context: Any):
    def handler(arguments: dict) -> str:
        if context.is_cancelled():
            raise InterruptedError("Resident tool call cancelled")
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
    return replace(tool, handler=handler)


def _contract_changes(saved: list[dict], current: list[dict]) -> list[dict]:
    """Tools added, removed or redefined since the snapshot, by alias."""
    def comparable(tool: dict) -> dict:
        return {key: value for key, value in tool.items() if key != "application"}
    before = {tool["alias"]: comparable(tool) for tool in saved}
    after = {tool["alias"]: comparable(tool) for tool in current}
    return [{"ref": (after.get(alias) or before[alias])["ref"], "alias": alias,
             "change": "added" if alias not in before else "removed" if alias not in after else "changed"}
            for alias in sorted(before.keys() | after.keys()) if before.get(alias) != after.get(alias)]


def _current_tool_selections(resident_id):
    from management_portal.hatg import routing
    from management_portal.hatg.contracts import InstructionCall, InstructionContext
    result = routing.execute(InstructionCall("GetResidentSettings", {"resident_id": resident_id}),
                             InstructionContext(caller=resident_id, entry="harness")).raise_for_error()
    if result.get("runtime_settings_access") != "available":
        raise PermissionError("Resident settings unavailable")
    return result["settings"].get("capability_config", {}).get("tools", [])


def prepare(invocation: Any, context: Any) -> Any:
    request = invocation.request
    resident_id = str((request.metadata or {}).get("resident_id") or "")
    if request.operation not in {"turn", "generate", "create", "fork", "compact"} or not resident_id.startswith("resident_"):
        return invocation
    options = dict(request.runtime_options or {})
    config = dict((options.get("runtime_settings") or {}).get("capability_config") or {})
    saved = (invocation.recovery_checkpoint or {}).get("capability_assembly")
    from ..providers.catalog import AGENT_PROVIDERS
    provider = AGENT_PROVIDERS.get(request.provider)
    fixed_session = bool(provider and provider.session_tools_fixed and invocation.session.backend_session_id)
    tools = list(invocation.harness_tools)
    observations: list[dict] = []
    tool_dependencies = {}
    supports_tools = "portal_tools" in capabilities_of(invocation)
    resource_selections = [item for item in config.get("tools", []) if item.get("enabled", True)]
    definitions = []
    native_refs = []
    required_mcp = set()
    hatg_ref = None
    if supports_tools and any(tool.name == "hatg_instruction" for tool in tools):
        hatg_ref = tool_store.builtin_tool_id("builtin:hatg_instruction")
    refs_to_read = {item["ref"] for item in resource_selections}
    current_selections = None
    selection_unavailable = False
    if saved is not None:
        try:
            current_selections = _current_tool_selections(resident_id)
        except InterruptedError:
            raise
        except Exception:
            LOGGER.warning("Current tool selections of %s unreadable; MCP tools marked unavailable", resident_id,
                           exc_info=True)
            current_selections = []
            selection_unavailable = True
        refs_to_read.update(item["ref"] for item in current_selections if item.get("enabled", True))
    if hatg_ref:
        refs_to_read.add(hatg_ref)
    records = {}
    batch_unavailable = False
    if refs_to_read:
        try:
            records = tool_store.get_tools(refs_to_read)
        except InterruptedError:
            raise
        except Exception:
            LOGGER.warning("Tool records for %s unreadable; selected tools marked unavailable", resident_id, exc_info=True)
            batch_unavailable = True
    def is_mcp(ref):
        return ((records.get(ref) or {}).get("mount") or {}).get("type") == "mcp"

    if current_selections is not None:
        if selection_unavailable:
            for item in resource_selections:
                if is_mcp(item["ref"]):
                    observations.append({"ref": item["ref"], "observation": "unknown", "reason": "tool_unavailable"})
                    if item.get("required"):
                        required_mcp.add(item["ref"])
        resource_selections = [item for item in resource_selections if not is_mcp(item["ref"])]
        resource_selections.extend(item for item in current_selections
                                   if item.get("enabled", True) and is_mcp(item["ref"]))
        options["runtime_settings"] = {
            **options.get("runtime_settings", {}), "capability_config": {**config, "tools": resource_selections}}
    if resource_selections:
        from .tool_mounts import mount_record
        for selection in resource_selections:
            ref = selection["ref"]
            if batch_unavailable:
                observations.append({"ref": ref, "observation": "unknown", "reason": "tool_unavailable"})
                continue
            try:
                record = records[ref]
                if (record.get("mount") or {}).get("type") == "mcp" and selection.get("required"):
                    required_mcp.add(ref)
                mounted = mount_record(record, selection.get("capabilities", []),
                                       invocation=invocation, context=context)
            except InterruptedError:
                raise
            except (KeyError, FileNotFoundError):
                observations.append({"ref": ref, "observation": "missing", "reason": "tool_missing"})
                continue
            except Exception:
                LOGGER.warning("Tool %s of %s could not be mounted", ref, resident_id, exc_info=True)
                observations.append({"ref": ref, "observation": "unknown", "reason": "tool_unavailable"})
                continue
            definitions.extend(mounted.definitions)
            observations.extend(mounted.observations)
            if any(item["reason"] == "mcp_server" for item in mounted.observations):
                native_refs.append(ref)
            tool_dependencies.update(mounted.tool_dependencies)
            for tool in mounted.tools:
                if tool.name != "hatg_instruction":
                    tools.append(tool)
    options["native_mcp_refs"] = native_refs
    if native_refs:
        from .mcp_projection import projected_mcp
        projection = projected_mcp(resident_id, request.provider, options, records=records)
        observations.extend(projection["observations"])
    if saved is not None:
        accepted = saved.get("tool_dependencies", {})
        changed = {(ref, name) for ref, operations in tool_dependencies.items()
                   for name, contract in operations.items() if contract != accepted.get(ref, {}).get(name)}
        tools = [tool for tool in tools if (tool.capability_ref, tool.local_name) not in changed]
        observations.extend({"ref": ref, "operation": name, "observation": "unknown", "reason": "recovery_tool_changed"}
                            for ref, name in sorted(changed))
    if not supports_tools:
        tools = []
    else:
        # The always-provided HATG function has the same resource identity in
        # assembly, settings and the directory. Harness-native functions remain
        # governed by Harness, not by Resident Tool selections.
        for position, tool in enumerate(tools):
            if tool.name == "hatg_instruction":
                tools[position] = replace(tool, capability_ref=hatg_ref)
                record = records.get(hatg_ref)
                if record is None or any(item["resource_id"] == hatg_ref for item in definitions):
                    continue
                definitions.append({key: record[key] for key in
                                    ("resource_id", "name", "title", "description", "usage")})
    counts = Counter(tool.name for tool in tools)
    observations.extend({"ref": tool.capability_ref or f"portal:{tool.name}", "observation": "unknown",
                         "reason": "alias_collision"} for tool in tools if counts[tool.name] > 1)
    tools = [tool for tool in tools if counts[tool.name] == 1]
    refs = {tool.capability_ref or f"portal:{tool.name}" for tool in tools}
    refs.update(item["ref"] for item in observations)
    for item in resource_selections:
        if item["ref"] not in refs:
            observations.append({"ref": item["ref"], "observation": "missing", "reason": "tool_missing"})
    declarations = []
    guarded = []
    for tool in tools:
        enabled = True
        selection = next((item for item in config.get("tools", [])
                          if item["ref"] == (tool.capability_ref or f"portal:{tool.name}")), None)
        pending = fixed_session and tool.name not in invocation.available_harness_tool_names
        application = ("disabled" if not enabled else "pending_session" if pending and selection
                       else "unknown" if pending else "this_turn")
        schema = {"name": tool.name, "description": tool.description, "input_schema": tool.input_schema}
        declarations.append({"ref": tool.capability_ref or f"portal:{tool.name}", "alias": tool.name,
                             "contract_digest": digest(schema), "selected": enabled,
                             "expose_schema": bool(enabled and tool.expose_schema),
                             "observation": "found", "delivery": "not_sent", "application": application})
        guarded.append(_guard(tool, context))
    frozen_config = {**config, "tools": [item for item in config.get("tools", []) if not is_mcp(item["ref"])]}
    snapshot = {"schema": "tfi.resident-assembly", "resident_id": resident_id,
                "execution_id": request.execution_id, "provider": request.provider,
                "backend_session_id": str(invocation.session.backend_session_id or ""),
                "backend_route_id": str(invocation.session.backend_route_id or ""),
                "settings_revision": (options.get("resident_assembly") or {}).get("settings_revision", ""),
                "adapter": str(getattr(provider, "adapter", "") or "model_api"),
                "runtime_package": str(getattr(provider, "runtime_package", "") or ""),
                "selection_digest": digest(options.get("runtime_settings", {}).get("capability_config", {})),
                "frozen_selection_digest": digest(frozen_config), "tools": declarations,
                "observations": observations,
                "tool_dependencies": tool_dependencies, "provider_managed": "unknown"}
    snapshot["tool_definitions"] = {item["resource_id"]: digest(item) for item in definitions}
    if saved is not None:
        # Only a changed Resident configuration fails recovery. A release that
        # restarts the Worker mid-turn may change Portal tool definitions (the
        # HATG tool lists every instruction); the turn continues on them.
        if (saved.get("execution_id") != request.execution_id or
                saved.get("frozen_selection_digest", digest(frozen_config)) != snapshot["frozen_selection_digest"]):
            raise ValueError("Resident capability configuration changed during execution recovery")
        changes = _contract_changes(saved.get("tools", []), declarations)
        if changes:
            context.emit("resident_capability_contract_changed", {"reason": "execution_recovery", "changes": changes})
        # Keep the originally accepted builtin operation contracts across retries.
        snapshot["tool_dependencies"] = deepcopy(saved.get("tool_dependencies", {}))
    # Unlike best-effort telemetry, this checkpoint must survive acceptance.
    # Persist this attempt's current assembly, including recovery observations
    # and session metadata. Later attempts may replace this checkpoint.
    context.record_capability_assembly(snapshot)
    options["resident_assembly"] = {**dict(options.get("resident_assembly") or {}), **snapshot}
    context.emit("resident_capability_assembly", snapshot)
    for item in observations:
        if item["ref"] in required_mcp and item["observation"] != "found":
            raise ValueError(f"Required MCP tool {item['ref']}: {item['reason']}")
    return replace(invocation, request=replace(request, runtime_options=options),
                   resident_tool_definitions=tuple(definitions),
                   harness_tools=tuple(guarded))


def require_offered_tools(invocation: Any, available_names: Any) -> None:
    """Report unavailable native offers without aborting the model turn."""
    if any(tool.expose_schema and tool.name not in available_names for tool in getattr(invocation, "harness_tools", ())):
        logging.getLogger(__name__).info("Provider omitted Resident tools from its catalog")


def observe_delivery(invocation: Any, context: Any, *, completed: bool,
                     available_names: Any = None) -> None:
    """Keep adapter transport evidence separate from configuration and business results."""
    assembly = invocation.request.runtime_options.get("resident_assembly") or {}
    if not isinstance(assembly, dict) or not assembly:
        return
    from ..providers.catalog import AGENT_PROVIDERS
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
