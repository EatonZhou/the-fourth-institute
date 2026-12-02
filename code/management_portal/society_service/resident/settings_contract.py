"""The two constrained parts of a Resident's current execution configuration.

Execution settings describe model and invocation policy. Harness configuration
describes the optional pipeline structure. API runtime_settings is their read
projection; execution requests may retain that projection as a dated snapshot.
"""
from __future__ import annotations

from management_portal.execution.accounts.selection_contract import QUOTA_SETTINGS

from copy import deepcopy
from typing import Any, Mapping


EXECUTION_SETTING_FIELDS = frozenset({
    "model", "reasoning_effort", "service_tier", "collaboration_mode",
    "permission_preset",
    "prompt_injection", "capability_config", "allow_subagents", "allow_request_permission", "updated_at", "updated_by",
    "prompt_context", "backend_options",
    "backend_role", "backend_role_fallback", "account_selection", *QUOTA_SETTINGS,
    "runtime_settings_authority", "runtime_settings_authority_at",
    "runtime_settings_authority_by",
})
RUNTIME_SETTING_FIELDS = EXECUTION_SETTING_FIELDS | {"agent_harness"}

REPORTING_DEFAULT = {"initiative": "off", "quality": "medium"}


def normalize_reporting(value: Any) -> dict[str, str]:
    if not isinstance(value, dict) or set(value) != set(REPORTING_DEFAULT):
        raise ValueError("reporting requires exactly initiative and quality")
    if value["initiative"] not in ("off", "low", "medium", "high"):
        raise ValueError("invalid reporting.initiative")
    if value["quality"] not in ("low", "medium", "high"):
        raise ValueError("invalid reporting.quality")
    return dict(value)


def split_runtime_settings(settings: Mapping[str, Any], *, backend: str = "") -> tuple[dict[str, Any], dict[str, Any]]:
    from management_portal.execution.resident import runtime_settings as resident_runtime_settings

    unknown = set(settings) - RUNTIME_SETTING_FIELDS
    if unknown:
        raise ValueError("Unsupported Resident execution settings: " + ", ".join(sorted(unknown)))
    normalized = resident_runtime_settings.normalize_settings(dict(settings), backend=backend)
    harness = normalized.pop("agent_harness")
    return normalized, harness


def runtime_settings_from_parts(
    execution_settings: Mapping[str, Any], harness_config: Mapping[str, Any], *, backend: str = "",
) -> dict[str, Any]:
    from management_portal.execution.resident import runtime_settings as resident_runtime_settings

    unknown = set(execution_settings) - EXECUTION_SETTING_FIELDS
    if unknown:
        raise ValueError("Unsupported Resident execution settings: " + ", ".join(sorted(unknown)))
    return resident_runtime_settings.normalize_settings({
        **deepcopy(dict(execution_settings)),
        "agent_harness": deepcopy(dict(harness_config)),
    }, backend=backend)


def stage_runtime_settings(record: dict[str, Any], settings: Mapping[str, Any]) -> dict[str, Any]:
    """Stage the canonical parts on a registration/update record, never a copy."""
    execution, harness = split_runtime_settings(settings, backend=record.get("backend", ""))
    record["execution_settings"] = execution
    record["harness_config"] = harness
    record.pop("runtime_settings", None)
    # Record timestamps describe the Resident as well as its
    # execution configuration. The other values only belong to these parts.
    for field in RUNTIME_SETTING_FIELDS - {"updated_at", "updated_by"}:
        record.pop(field, None)
    return runtime_settings_from_parts(execution, harness, backend=record.get("backend", ""))
