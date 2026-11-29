"""Read-only projection of Tool selections and catalog metadata."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .resident_capability_settings import desired_capability_config


def tool_settings_projection(settings: Mapping[str, Any]) -> dict:
    """Resolve presentation metadata without opening a configured mount."""
    from management_portal.resources.tool_store import get_tools, get_tool_by_key

    builtin = get_tool_by_key("builtin:hatg_instruction")
    refs = [selection["ref"] for selection in desired_capability_config(settings)["tools"]]
    records = get_tools(refs)
    missing = [ref for ref in refs if ref not in records]
    return {"always_provided_tools": [{"ref": builtin["resource_id"], "name": builtin["title"]}],
            "missing_tool_refs": missing}


def validate_selected_tools(selections, previous):
    from management_portal.resources.tool_store import get_tools

    existing = {entry["ref"]: entry for entry in previous}
    records = get_tools(entry["ref"] for entry in selections)
    for entry in selections:
        ref = entry["ref"]
        record = records.get(ref)
        if record is None:
            if existing.get(ref) == entry:
                continue
            raise ValueError(f"Tool no longer exists: {ref}") from None
        if record.get("tool_key") == "builtin:hatg_instruction":
            raise ValueError("hatg_instruction is always provided")
        if "capabilities" in entry and (record.get("mount") or {}).get("type") != "builtin":
            raise ValueError("Only builtin tools accept capabilities")
