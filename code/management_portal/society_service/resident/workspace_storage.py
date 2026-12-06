"""Resident usage relationships. WorkspaceStore owns paths and lifecycle."""
from __future__ import annotations

import copy
from typing import Any, Iterable, Mapping
from management_portal.resources.workspace.store import canonical_path
from ...identity import resource_ids as identity_contract

BINDING_FIELDS = ("workspace_id", "purpose")
DERIVED_FIELDS = frozenset({"workspace_path", "workspace_root", "default_cwd",
    "workspace_paths", "owned_workspace"})
WORKSPACE_SCHEMA_SQL = (
    """CREATE TABLE resident_workspace_bindings (
        resident_id TEXT NOT NULL REFERENCES residents(resident_id) ON DELETE CASCADE,
        workspace_id TEXT NOT NULL CHECK (workspace_id ~ '^workspace_[0-9a-f]{12}$'),
        purpose TEXT NOT NULL,
        PRIMARY KEY (resident_id, workspace_id)
    )""",
    "CREATE INDEX resident_workspace_id_idx ON resident_workspace_bindings(workspace_id)",
    "CREATE UNIQUE INDEX residents_owned_workspace_idx ON residents(owned_workspace_id)",
)


def cleanup_deleted_workspace_bindings(objects, cause):
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    from management_common.state import deletions
    from ..state_store import get_lineage_data_store
    from . import record_domain

    store = get_lineage_data_store()
    with store.database.transaction() as conn:
        get_directory_cleanup_store().lock(conn)
        for workspace in objects:
            wid = workspace["resource_id"]
            deleted = deletions.get(conn, "workspace", wid)
            if not deleted or deleted["cause"] != cause:
                raise ValueError(f"Workspace deletion identity mismatch: {wid}")
            affected = conn.execute("""
                WITH removed AS (
                    DELETE FROM resident_workspace_bindings WHERE workspace_id=%s RETURNING resident_id
                )
                SELECT resident_id FROM removed UNION
                SELECT resident_id FROM residents WHERE owned_workspace_id=%s
                ORDER BY resident_id""", (wid, wid)).fetchall()
            for row in affected:
                rid = row["resident_id"]
                record_domain.lifecycle_operations().enqueue_cleanup(
                    rid, [{"kind": "workspace_document", "resident_id": rid}], connection=conn
                )


def normalize_binding(binding: Mapping[str, Any]) -> dict[str, Any]:
    return _normalize_binding(binding, canonical_path)


def _normalize_binding(binding, canonicalize):
    unknown = set(binding) - set(BINDING_FIELDS) - {"path"}
    if unknown:
        raise ValueError("Unknown Workspace binding fields: " + ", ".join(sorted(unknown)))
    value = {field: binding.get(field, "") for field in BINDING_FIELDS}
    identity_contract.validate_id(value["workspace_id"], "workspace")
    if not isinstance(value["purpose"], str):
        raise ValueError("Workspace purpose must be text")
    if "path" in binding and binding["path"] != canonicalize(binding["path"]):
        raise ValueError("Workspace binding path must be canonical")
    return value


def normalize_bindings(bindings):
    values = [normalize_binding(binding) for binding in bindings]
    if len({value["workspace_id"] for value in values}) != len(values):
        raise ValueError("Duplicate Workspace binding")
    return sorted(values, key=lambda value: value["workspace_id"])


def replace_bindings(connection, resident_id, bindings):
    identity_contract.validate_id(resident_id, "resident")
    values = normalize_bindings(bindings)
    old = bindings_for_residents(connection, [resident_id])[resident_id]
    before = {item["workspace_id"]: item for item in old}
    after = {item["workspace_id"]: item for item in values}
    changed = [item for wid, item in after.items() if before.get(wid) != item]
    if changed:
        from ..workspace_dependencies import require_active_workspaces

        require_active_workspaces((item["workspace_id"] for item in changed), connection=connection)
    removed = list(before.keys() - after.keys())
    if removed:
        connection.execute("DELETE FROM resident_workspace_bindings WHERE resident_id=%s AND workspace_id=ANY(%s)",
                           (resident_id, removed))
    if changed:
        connection.executemany("INSERT INTO resident_workspace_bindings(resident_id,workspace_id,purpose) VALUES (%s,%s,%s) "
                               "ON CONFLICT(resident_id,workspace_id) DO UPDATE SET purpose=excluded.purpose",
                               [(resident_id, item["workspace_id"], item["purpose"]) for item in changed])


def bindings_for_residents(connection, resident_ids):
    ids = list(dict.fromkeys(resident_ids))
    result = {rid: [] for rid in ids}
    if ids:
        for row in connection.execute("SELECT resident_id,workspace_id,purpose FROM resident_workspace_bindings "
                                      "WHERE resident_id=ANY(%s) ORDER BY resident_id,workspace_id", (ids,)).fetchall():
            result[row["resident_id"]].append({field: row[field] for field in BINDING_FIELDS})
    return result


def project_records(records, bindings_by_resident, workspace_paths, lineage_folders):
    # A projection observes paths once per batch. No filesystem observation is
    # retained across calls or reused by a later write/registration decision.
    canonical_paths = {}

    def canonicalize(path):
        if path not in canonical_paths:
            canonical_paths[path] = canonical_path(path)
        return canonical_paths[path]

    result = []
    for record in records:
        value = copy.deepcopy(dict(record))
        rid = value["resident_id"]
        if value.get("deleted_at"):
            for field in DERIVED_FIELDS:
                value.pop(field, None)
            value["workspace_bindings"] = []
            result.append(value)
            continue
        folder = lineage_folders.get(value["lineage_id"])
        own_id = value["owned_workspace_id"]
        value["owned_workspace"] = {"workspace_id": own_id, "path": workspace_paths[own_id]}
        value["workspace_bindings"] = [
            {**_normalize_binding(binding, canonicalize),
             "path": workspace_paths[binding["workspace_id"]]}
            for binding in bindings_by_resident.get(rid, [])
            if workspace_paths[binding["workspace_id"]]]
        if folder is not None:
            value["workspace_path"] = canonicalize(folder)
            from pathlib import Path
            value["workspace_root"] = str(Path(folder).parent)
        _apply_binding_projection(value, canonicalize)
        result.append(value)
    return result


def apply_binding_projection(record):
    _apply_binding_projection(record, canonical_path)


def _apply_binding_projection(record, canonicalize):
    own_id = record["owned_workspace_id"]
    identity_contract.validate_id(own_id, "workspace")
    own = record["owned_workspace"]
    if own["workspace_id"] != own_id:
        raise ValueError("Resident owned Workspace identity mismatch")
    # Bindings carry no order of their own: a saved record lists them as
    # storage reads them back, so every projection of it is the same.
    bindings = sorted(record["workspace_bindings"], key=lambda binding: binding["workspace_id"])
    values = [_normalize_binding(binding, canonicalize) for binding in bindings]
    if len({value["workspace_id"] for value in values}) != len(values):
        raise ValueError("Duplicate Workspace binding")
    if own_id in {value["workspace_id"] for value in values}:
        raise ValueError("Owned Workspace cannot also be an additional binding")
    record["workspace_bindings"] = bindings
    record["default_cwd"] = canonicalize(own["path"]) if own["path"] else ''
    record["workspace_paths"] = [binding["path"] for binding in bindings]
