from __future__ import annotations

from ..society_ports import society

from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from stat import S_ISDIR
from typing import TYPE_CHECKING, NamedTuple

from ..errors import ResourceOperationError
from . import folder_files

if TYPE_CHECKING:
    from ..service import ResourceService


def _root(record):
    raw = (record.get("attributes") or {}).get("path")
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        raise ResourceOperationError("workspace_content_root_invalid", "Workspace has no valid registered path", 500)
    root = Path(raw)
    if not root.is_absolute() or len(root.parts) < 2 or ".." in root.parts:
        raise ResourceOperationError("workspace_content_root_invalid", "Workspace requires an absolute registered directory", 500)
    return root


class _ReferenceRoots(NamedTuple):
    service: ResourceService
    actor: str
    ids: set[str]
    records: dict[str, dict]
    hidden: set[str]


_reference_roots = ContextVar("workspace_reference_roots", default=None)


@contextmanager
def reference_roots(service, ids, actor):
    """Share registration and personal-folder reads only among bare Workspace references."""
    from ..collaboration_registry import descriptor_resource_record

    service.resource_types.require("workspace")
    records = service._collaboration.workspace_descriptors(ids, project=descriptor_resource_record)
    allowed = [record for record in records.values() if service._access.can_read(record, actor=actor)]
    hidden = society().hidden_private_ids(actor, allowed) if allowed else set()
    token = _reference_roots.set(_ReferenceRoots(service, actor, ids, records, hidden))
    try:
        yield
    finally:
        _reference_roots.reset(token)
        ids.clear()


def _resolve(service: "ResourceService", address, *, actor="", **_context):
    root_id, separator, _suffix = address.partition("/")
    if separator:
        raise ValueError("Workspace file address requires <workspace-id>/file/<relative-path>")
    from ..collaboration_registry import descriptor_resource_record

    batch = _reference_roots.get()
    batched = batch and batch.service is service and batch.actor == actor and root_id in batch.ids
    record = batch.records[root_id] if batched else descriptor_resource_record(service._collaboration.get(root_id))
    attributes = record.get("attributes") or {}
    service._access.authorize_read(record, actor=actor)
    hidden = batch.hidden if batched else society().hidden_private_ids(actor, [record])
    if root_id in hidden:
        raise PermissionError(f"Workspace access denied: {root_id}")
    # The descriptor is authoritative even while discovery is stale.
    result = {
        "address": address,
        "root_id": root_id,
        "resource_type": "workspace",
        "target_kind": "workspace",
        "record": record,
        "exists": True,
        "portal_url": record.get("url", ""),
    }
    try:
        path = Path(str(attributes.get("path") or ""))
        result["directory_status"] = "available" if S_ISDIR(path.stat().st_mode) else "not_directory"
    except FileNotFoundError:
        result["directory_status"] = "missing"
    except OSError:
        result["directory_status"] = "unavailable"
    return result


def authorize_file(actor, root_id, root, parts):

    if not society().workspace_reaches(actor, root_id, write=False, path=str(root.joinpath(*parts))):
        raise PermissionError(f"File access denied: {root_id}")


def _read_content(resolved, *, max_bytes=4 * 1024 * 1024, **_context):
    raise ValueError("Workspace root has no byte content; use <workspace-id>/file/<relative-path>")


def install_resolver(service: "ResourceService") -> None:
    folder_files.register(
        service, "workspace", lambda address, **context: _resolve(service, address, **context),
        root=lambda resolved: _root(resolved["record"]), authorize=authorize_file, hide=True,
        read_resource=_read_content, reference_roots=reference_roots,
    )


UPDATE_CONTRACT = {
    "$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object",
    "description": "更新 Workspace 元数据；领域持锁复核权限和版本，不接受路径或归属变更。",
    "required": ["expected_version"], "additionalProperties": False,
    "anyOf": [{"required": ["title"]}, {"required": ["summary"]}],
    "properties": {
        "expected_version": {"type": "string", "pattern": r"\S", "description": "当前资源版本字符串；可由调用信封提供。"},
        "title": {"type": "string", "pattern": r"^(?![\s\S]*\u0000)[\s\S]*\S[\s\S]*$", "description": "非空名称；禁止 NUL。"},
        "summary": {"type": "string", "maxLength": 2000, "pattern": r"^[^\u0000]*$", "description": "说明，最多 2000 字符；允许空串，禁止 NUL。"},
    },
}


def install_mutation_provider(service: "ResourceService", *, unregister_workspace) -> None:
    from management_portal import permission_system
    from ..collaboration_registry import descriptor_resource_record
    from ..workspace.store import get_workspace_store

    def update(resource_id, payload, *, actor=""):
        unknown = set(payload) - {"title", "summary", "expected_version"}
        if unknown:
            raise ValueError("Workspace update only accepts title, summary and expected_version: " + ", ".join(sorted(unknown)))
        if "title" in payload and payload["title"] is None:
            raise ValueError("Workspace title must be a nonempty string")
        if "summary" in payload and payload["summary"] is None:
            raise ValueError("Workspace summary must be text")

        def authorize(descriptor):
            record = descriptor_resource_record(descriptor)
            if society().hidden_private_ids(actor, [record]):
                raise KeyError(resource_id)
            if resource_id not in permission_system.permitted_ids(actor, "UpdateResource", "resource_id", [resource_id]):
                raise PermissionError("Workspace update is not permitted")

        descriptor = get_workspace_store().update_metadata(
            resource_id, title=payload.get("title"), summary=payload.get("summary"),
            expected_version=payload.get("expected_version"), authorize=authorize,
        )
        return descriptor_resource_record(descriptor)

    def unregister(resource_id, *, actor="", preserve_files=False):

        def authorize(descriptor):
            record = descriptor_resource_record(descriptor)
            if society().hidden_private_ids(actor, [record]):
                raise KeyError(resource_id)
            if resource_id not in permission_system.permitted_ids(actor, "UnregisterResource", "resource_id", [resource_id]):
                raise PermissionError("无权注销此 Workspace（UnregisterResource）")

        options = {"preserve_files": True} if preserve_files else {}
        return unregister_workspace(resource_id, actor=actor, authorize=authorize, **options)

    service.register_mutation_provider("workspace", update=update, unregister=unregister,
                                      unregister_preserving_files=lambda resource_id, *, actor="":
                                          unregister(resource_id, actor=actor, preserve_files=True),
                                      update_contract=UPDATE_CONTRACT)
