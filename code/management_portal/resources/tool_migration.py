"""Explicit activation-time conversion of per-operation Tool resources."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from management_portal.tool_mounts import valid_tool_name

from management_common.resource_identity import get_resource_type_registry
from . import tool_store


def missing_user_names(records):
    used = {record["name"] for record in records.values() if record.get("name")}
    fallback = {"tool" + rid.split("_")[1]: rid for rid, record in records.items()
                if record.get("mount") and not record.get("name") and not record.get("tool_key")}
    names = {}
    for rid in sorted(fallback.values()):
        record = records[rid]
        name = record["mount"].get("name") or re.sub(r"[^a-zA-Z0-9]", "_", record["title"])
        if not valid_tool_name(name) or name in used or fallback.get(name, rid) != rid:
            name = "tool" + rid.split("_")[1]
        if name in used:
            raise ValueError(f"Tool migration fallback name is occupied: {rid}")
        names[rid] = name
        used.add(name)
    return names


# Persisted key suffixes are historical data; feature modules no longer declare them.
OLD_OPERATIONS = {
    "paper.translation_binding": "GetPaperTranslationBinding",
    "paper.export_bibtex": "ExportPaperBibtex",
    "pulse.read": "GetPulse",
    "pulse.publish": "PublishPulseItem",
    "pulse.unpublish": "UnpublishPulseItem",
    "telepus.weixin_notifications_read": "GetTelepusWeixinNotifications",
    "telepus.weixin_notifications_update": "UpdateTelepusWeixinNotifications",
    "telepus.weixin_start": "StartTelepusWeixinBinding",
    "telepus.weixin_read": "GetTelepusWeixinBinding",
    "telepus.weixin_pin": "SubmitTelepusWeixinPin",
    "telepus.weixin_unbind": "UnbindTelepusWeixin",
    "telepus.status": "GetTelepusStatus",
    "telepus.set_enabled": "SetTelepusEnabled",
    "telepus.telegram_bind": "BindTelepusContact",
    "telepus.telegram_unbind": "UnbindTelepusContact",
}


def native_connection(document):
    """Convert retired MCP fields only at the explicit, locked cutover."""
    from copy import deepcopy
    from management_portal.tool_mounts import validate_mcp_connection
    connection = deepcopy(document)
    if not isinstance(connection, dict):
        raise ValueError("Invalid stored MCP connection")
    connection.pop("protocol_version", None)
    if "timeout_seconds" in connection:
        previous = connection.pop("timeout_seconds")
        if "tool_timeout_seconds" in connection and connection["tool_timeout_seconds"] != previous:
            raise ValueError("Conflicting MCP tool timeouts")
        connection["tool_timeout_seconds"] = previous
    transport = connection.get("transport")
    if isinstance(transport, dict):
        transport.pop("env_allowlist", None)
    return validate_mcp_connection(connection)


def plan_resources(records, definitions, *, apply):
    from .tool_store import normalized_definitions
    modules = normalized_definitions(definitions)
    by_key = {r["tool_key"]: r for r in records.values() if r.get("tool_key")}
    occupied = dict(records)
    updates, targets, retired = {}, {}, {}
    for key, fields in modules.items():
        current = by_key.get(key)
        if key == "builtin:hatg_instruction" and "portal:hatg_instruction" in by_key:
            if current:
                raise ValueError("Both old and new hatg_instruction identities exist")
            current = by_key["portal:hatg_instruction"]
        if current:
            rid = current["resource_id"]
        elif apply:
            rid = get_resource_type_registry().new_id("tool", occupied)
        else:
            rid = key  # A preview references planned modules without allocating identities.
        targets[key] = rid
        occupied[rid] = True
        fields = dict(fields, tool_key=key)
        if not current or any(current.get(k) != v for k, v in fields.items()):
            updates[rid] = fields

    mappings = {}
    for suffix, op in OLD_OPERATIONS.items():
        key = "builtin:" + suffix.split(".")[0]
        if key in targets and op in modules[key]["capabilities"]:
            mappings["application:" + suffix] = (targets[key], op)

    names = missing_user_names(records)
    aliases = {op: suffix for suffix, op in OLD_OPERATIONS.items()}
    mcp = set()
    for rid, record in records.items():
        key = record.get("tool_key", "")
        mount = record.get("mount") or {}
        if key.startswith("portal:") and key != "portal:hatg_instruction":
            suffix = key.removeprefix("portal:")
            target = mappings.get("application:" + suffix)
            if not target or mount != {"type": "portal", "name": target[1]}:
                raise ValueError(f"Unknown legacy builtin declaration: {key}")
            retired[rid] = key
            mappings[rid] = target
        elif not key:
            fields = {"name": names[rid]} if rid in names else {}
            if mount.get("type") == "portal":
                op = mount["name"]
                module = aliases[op].split(".")[0] if op != "hatg_instruction" else op
                if "builtin:" + module not in targets:
                    raise ValueError(f"Missing module for mounted tool {rid}")
                fields["mount"] = {"type": "builtin", "name": module}
                mappings[rid] = (rid, op)
            if mount.get("type") == "mcp":
                mcp.add(rid)
                connection = native_connection(mount.get("connection"))
                if connection != mount.get("connection"):
                    fields["mount"] = {"type": "mcp", "connection": connection}
            if fields:
                updates[rid] = fields
    seen = set()
    for rid in (records.keys() | updates.keys()) - retired.keys():
        name = updates.get(rid, {}).get("name", records.get(rid, {}).get("name"))
        if name is not None:
            if name in seen:
                raise ValueError(f"Duplicate Tool name after migration: {name}")
            seen.add(name)
    return updates, retired, mappings, mcp


def merge_selections(entries, mappings, mcp):
    merged = {}
    for original in entries:
        entry = dict(original)
        ref = entry["ref"]
        if ref.startswith("application:") and ref not in mappings:
            raise ValueError(f"Unknown legacy tool selection {ref}")
        if ref in mcp:
            entry.pop("capabilities", None)
        if ref in mappings:
            ref, operation = mappings[ref]
            entry.update(ref=ref, capabilities=[operation])
        current = merged.get(ref)
        if current is None:
            merged[ref] = entry
        else:
            current["enabled"] = current.get("enabled", True) or entry.get("enabled", True)
            current["required"] = current.get("required", False) or entry.get("required", False)
            if "capabilities" in current and "capabilities" in entry:
                current["capabilities"] = sorted(set(current["capabilities"]) | set(entry["capabilities"]))
            else:
                current.pop("capabilities", None)
    return list(merged.values())


def migrate(*, apply=False):
    from management_common.portal_database import portal_database
    from management_common.postgres_database import atomic_transaction
    from management_common.json_columns import json_value
    from management_portal.society_service.tool_selection_migration import migrate_selections
    from .providers.tool import module_definitions

    registry = tool_store.get_registry_store()
    lineage = portal_database(schema="lineage")
    definitions = module_definitions()
    if not apply:
        with registry.database.readonly_snapshot() as conn:
            rows = conn.execute("SELECT document_id,document_json FROM registry_documents WHERE collection='tool'").fetchall()
        records = {row["document_id"]: json_value(row["document_json"]) for row in rows}
        updates, retired, mapping, mcp = plan_resources(records, definitions, apply=apply)
        with lineage.readonly_snapshot() as conn:
            changed = migrate_selections(conn, lambda entries: merge_selections(entries, mapping, mcp), apply=False)
    else:
        registry._ensure()
        with atomic_transaction(registry.database, lineage), registry.writer("tool", "tool_versions") as writer:
            records = writer.documents("tool")
            updates, retired, mapping, mcp = plan_resources(records, definitions, apply=apply)
            now = datetime.now(timezone.utc).isoformat()
            for rid, fields in updates.items():
                old = records.get(rid, {})
                record = {**old, **fields, "resource_id": rid, "resource_type": "tool",
                          "version": old.get("version", 0) + 1, "updated_at": now,
                          "created_at": old.get("created_at", now)}
                writer.put("tool", rid, record)
                tool_store._audit(writer, record, actor="system:migration", operation="migrate")
            with lineage.transaction() as conn:
                changed = migrate_selections(conn, lambda entries: merge_selections(entries, mapping, mcp), apply=True)
            for rid, key in retired.items():
                tool_store.retire_builtin_tool(writer, rid, expected_key=key)
            tool_store.initialize_tool_indexes()
    return {"mode": "apply" if apply else "preflight", "resource_updates": len(updates),
            "retired_tools": len(retired), "resident_updates": changed}
