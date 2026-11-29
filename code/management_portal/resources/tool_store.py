"""Tool records and transactional revision audit owned by ResourceService."""
from __future__ import annotations

import re
from functools import lru_cache
from datetime import datetime, timezone

from management_common.resource_identity import get_resource_type_registry
from management_portal.tool_mounts import valid_tool_name
from .registry_store import get_registry_store
from .errors import ResourceOperationError, ResourceVersionConflict

COLLECTION = "tool"
AUDIT_COLLECTION = "tool_versions"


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


def initialize_tool_indexes():
    store = get_registry_store()
    with store.writer(COLLECTION, AUDIT_COLLECTION) as writer:
        records = writer.documents(COLLECTION)
        if any((r.get("mount") or {}).get("type") == "portal" for r in records.values()):
            raise RuntimeError("Legacy mounts require the explicit Tool activation migration")
        for rid, name in missing_user_names(records).items():
            old = records[rid]
            record = dict(old, name=name, version=old["version"] + 1,
                          updated_at=datetime.now(timezone.utc).isoformat())
            writer.put(COLLECTION, rid, record)
            _audit(writer, record, actor="system:migration", operation="migrate_name")
        for field, index in (("tool_key", "tool_key_unique"), ("name", "tool_name_unique")):
            # Keep the name index valid across retained TEXT / JSONB registry upgrades.
            document = "document_json::text::jsonb" if field == "name" else "document_json::jsonb"
            writer.connection.execute(
                f'CREATE UNIQUE INDEX IF NOT EXISTS {index} ON "{store.database.schema}".registry_documents '
                f"(({document}->>'{field}')) "
                f"WHERE collection='tool' AND {document} ? '{field}'"
            )


@lru_cache(maxsize=64)
def _builtin_id(store, key):
    return get_tool_by_key(key)["resource_id"]


def builtin_tool_id(key):
    return _builtin_id(get_registry_store(), key)


def get_tool(resource_id):
    get_resource_type_registry().validate(resource_id, "tool")
    record = get_registry_store().get(COLLECTION, resource_id)
    if record is None:
        raise KeyError(resource_id)
    return record


def get_tools(resource_ids):
    """Read the requested Tool records together, after validating every ref."""
    ids = list(resource_ids)
    registry = get_resource_type_registry()
    for resource_id in ids:
        registry.validate(resource_id, "tool")
    return get_registry_store().get_many(COLLECTION, ids)


def get_tool_by_key(tool_key):
    store = get_registry_store()
    store._ensure()
    with store.database.read_current() as connection:
        row = connection.execute(
            "SELECT document_json FROM registry_documents "
            "WHERE collection='tool' AND document_json::jsonb ? 'tool_key' AND document_json::jsonb->>'tool_key'=%s",
            (tool_key,),
        ).fetchone()
    if row is None:
        raise KeyError(tool_key)
    from management_common.json_columns import json_value
    return json_value(row['document_json'])


def builtin_mount_identities():
    """Read only the identity fields needed by tool discovery, including user-named mounts."""
    store = get_registry_store()
    store._ensure()
    with store.database.read_current() as connection:
        return connection.execute(
            "SELECT document_id AS resource_id, document_json::jsonb->>'tool_key' AS tool_key, "
            "document_json::jsonb->>'name' AS name, document_json::jsonb#>>'{mount,name}' AS module "
            "FROM registry_documents WHERE collection='tool' "
            "AND document_json::jsonb#>>'{mount,type}'='builtin' ORDER BY document_id"
        ).fetchall()


def list_tools():
    return list(get_registry_store().documents(COLLECTION).values())


def normalized_definitions(declarations):
    from .tool_contracts import normalize_fields
    content = {}
    for key, fields in declarations.items():
        normalized = normalize_fields({k: v for k, v in fields.items() if k != "capabilities"}, builtin=True)
        name = normalized.get("name")
        if (not isinstance(name, str) or key != "builtin:" + name
                or normalized.get("mount") != {"type": "builtin", "name": name}):
            raise ValueError(f"Invalid builtin Tool declaration: {key}")
        capabilities = fields["capabilities"]
        if (not isinstance(capabilities, list) or not all(isinstance(n, str) and n for n in capabilities)
                or len(capabilities) != len(set(capabilities))):
            raise ValueError(f"Invalid capabilities for {key}")
        content[key] = dict(normalized, capabilities=capabilities)
    return content


def ensure_builtin_tools(declarations):
    """Reconcile code declarations under the shared collection lock.

    Unchanged and retired declarations retain their IDs, revisions and audit.
    The unique key index and database lock also cover separate startup processes.
    This is an internal code-owner operation, not a public mutation field.
    """
    content = normalized_definitions(declarations)
    store = get_registry_store()
    with store.writer(COLLECTION, AUDIT_COLLECTION) as writer:
        records = writer.documents(COLLECTION)
        if any(str(record.get("tool_key", "")).startswith("portal:") for record in records.values()):
            raise RuntimeError("Run the explicit builtin Tool migration before starting ResourceService")
        by_key = {record['tool_key']: record for record in records.values() if record.get('tool_key')}
        for key, fields in content.items():
            current = by_key.get(key)
            if current is not None and all(current.get(name) == fields.get(name)
                                           for name in fields):
                continue
            now = datetime.now(timezone.utc).isoformat()
            identifier = current['resource_id'] if current else get_resource_type_registry().new_id('tool', records)
            record = {'resource_id': identifier, 'resource_type': 'tool', 'tool_key': key, **fields,
                      'version': current['version'] + 1 if current else 1,
                      'created_at': current['created_at'] if current else now, 'updated_at': now}
            writer.put(COLLECTION, identifier, record)
            _audit(writer, record, actor='service:resource', operation='builtin_update' if current else 'builtin_register')
            records[identifier] = by_key[key] = record
    return by_key


def _mutable(record):
    if record.get("tool_key"):
        raise ResourceOperationError("resource.tool_builtin_readonly", "Portal 内置工具由代码维护，不能修改或撤销", 403)


def _audit(writer, record, *, actor, operation):
    writer.put(AUDIT_COLLECTION, f"{record['resource_id']}:{record['version']}", {
        "resource_id": record["resource_id"], "version": record["version"],
        "actor": actor, "operation": operation, "record": record,
    })


def register_tool(fields, *, resource_id, actor):
    from .tool_contracts import normalize_fields
    content = normalize_fields(fields)
    get_resource_type_registry().validate(resource_id, "tool")
    store = get_registry_store()
    with store.writer(COLLECTION, AUDIT_COLLECTION) as writer:
        existing = writer.get(COLLECTION, resource_id)
        if existing is not None:
            return existing  # ResourceService's operation reservation verified the retry.
        _check_name(writer, content, resource_id)
        now = datetime.now(timezone.utc).isoformat()
        record = {"resource_id": resource_id, "resource_type": "tool", **content,
                  "version": 1, "created_at": now, "updated_at": now}
        writer.put(COLLECTION, resource_id, record)
        _audit(writer, record, actor=actor, operation="register")
        from management_common.resource_lifecycle import record_allocation
        record_allocation(resource_id)
    return record


def update_tool(resource_id, changes, *, actor):
    from .tool_contracts import normalize_fields
    store = get_registry_store()
    with store.writer(COLLECTION, AUDIT_COLLECTION) as writer:
        current = writer.get(COLLECTION, resource_id)
        if current is None:
            raise KeyError(resource_id)
        _mutable(current)
        expected = changes.get("expected_version")
        if expected is not None and str(expected) != str(current["version"]):
            raise ResourceVersionConflict(expected_version=expected, current_version=str(current["version"]))
        content = {key: current[key] for key in ("name", "title", "description", "usage", "mount") if key in current}
        content.update({key: value for key, value in changes.items() if key != "expected_version"})
        content = normalize_fields(content)
        _check_name(writer, content, resource_id)
        record = {key: value for key, value in current.items() if key != "mount"}
        record.update(content, version=current["version"] + 1, updated_at=datetime.now(timezone.utc).isoformat())
        writer.put(COLLECTION, resource_id, record)
        _audit(writer, record, actor=actor, operation="update")
    return record


def unregister_tool(resource_id, *, actor):
    store = get_registry_store()
    with store.writer(COLLECTION, AUDIT_COLLECTION) as writer:
        current = writer.get(COLLECTION, resource_id)
        if current is None:
            raise KeyError(resource_id)
        _mutable(current)
        record = {**current, "version": current["version"] + 1,
                  "updated_at": datetime.now(timezone.utc).isoformat()}
        _audit(writer, record, actor=actor, operation="unregister")
        writer.delete(COLLECTION, resource_id)
    return record


def _check_name(writer, fields, identifier):
    if "name" not in fields:
        return
    store = get_registry_store()
    row = writer.connection.execute(
        f'SELECT 1 FROM "{store.database.schema}".registry_documents '
        "WHERE collection='tool' AND document_json::text::jsonb ? 'name' AND document_json::text::jsonb->>'name'=%s "
        "AND document_id<>%s", (fields["name"], identifier),
    ).fetchone()
    if row:
        raise ResourceOperationError("invalid_argument", "工具名已被使用")


def retire_builtin_tool(writer, resource_id, *, expected_key):
    record = writer.get(COLLECTION, resource_id)
    if not record or not expected_key.startswith("portal:") or record.get("tool_key") != expected_key:
        raise ValueError("Unexpected legacy tool identity")
    retired = dict(record, version=record["version"] + 1, updated_at=datetime.now(timezone.utc).isoformat())
    _audit(writer, retired, actor="system:migration", operation="retire")
    writer.delete(COLLECTION, resource_id)
