"""Tool records and transactional revision audit owned by ResourceService."""
from __future__ import annotations

from datetime import datetime, timezone

from management_common.resource_identity import get_resource_type_registry
from .registry_store import get_registry_store
from .errors import ResourceOperationError, ResourceVersionConflict

COLLECTION = "tool"
AUDIT_COLLECTION = "tool_versions"


def _registry():
    store = get_registry_store()
    # The collection lock also serializes first use across Dev/Release processes.
    with store.writer(COLLECTION) as writer:
        writer.connection.execute(
            f'CREATE UNIQUE INDEX IF NOT EXISTS tool_key_unique ON "{store.database.schema}".registry_documents '
            "((document_json->>'tool_key')) WHERE collection='tool' AND document_json ? 'tool_key'"
        )
    return store


def get_tool(resource_id):
    get_resource_type_registry().validate(resource_id, "tool")
    record = get_registry_store().get(COLLECTION, resource_id)
    if record is None:
        raise KeyError(resource_id)
    return record


def get_tool_by_key(tool_key):
    store = get_registry_store()
    store._ensure()
    with store.database.read_current() as connection:
        row = connection.execute(
            "SELECT document_json FROM registry_documents WHERE collection='tool' AND document_json->>'tool_key'=%s",
            (tool_key,),
        ).fetchone()
    if row is None:
        raise KeyError(tool_key)
    from management_common.json_columns import json_value
    return json_value(row['document_json'])


def list_tools():
    return list(get_registry_store().documents(COLLECTION).values())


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
    store = _registry()
    with store.writer(COLLECTION, AUDIT_COLLECTION) as writer:
        existing = writer.get(COLLECTION, resource_id)
        if existing is not None:
            return existing  # ResourceService's operation reservation verified the retry.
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
    store = _registry()
    with store.writer(COLLECTION, AUDIT_COLLECTION) as writer:
        current = writer.get(COLLECTION, resource_id)
        if current is None:
            raise KeyError(resource_id)
        _mutable(current)
        expected = changes.get("expected_version")
        if expected is not None and str(expected) != str(current["version"]):
            raise ResourceVersionConflict(expected_version=expected, current_version=str(current["version"]))
        content = {key: current[key] for key in ("title", "description", "usage", "mount") if key in current}
        content.update({key: value for key, value in changes.items() if key != "expected_version"})
        content = normalize_fields(content)
        record = {key: value for key, value in current.items() if key != "mount"}
        record.update(content, version=current["version"] + 1, updated_at=datetime.now(timezone.utc).isoformat())
        writer.put(COLLECTION, resource_id, record)
        _audit(writer, record, actor=actor, operation="update")
    return record


def unregister_tool(resource_id, *, actor):
    store = _registry()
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
