from __future__ import annotations

from ..society_ports import society
from ..service_ports import service_ports

from management_common.canonical_json import canonical_json
from typing import TYPE_CHECKING, Any

from . import folder_files, workspace
from .common import canonical_record, canonical_resolution

if TYPE_CHECKING:
    from ..service import ResourceService


READABLE_TYPES = frozenset({"resident", "lineage", "family"})


def _resolution(service: "ResourceService", address: object, **context: Any):
    from .. import indexed_content

    clean_address = str(address or "").strip()
    root_id, _, suffix = clean_address.partition("/")
    if root_id.startswith("lineage_") and suffix.startswith("program/"):
        from ..portal import portal_url_for_address

        resolved = canonical_resolution(
            indexed_content.resolve_indexed_resource_address(
                root_id,
                actor=str(context.get("actor") or ""),
                resource_service=service,
            )
        )
        namespace, item_id = society().parse_program_resource_suffix(suffix)
        resolved.update({
            "address": clean_address,
            "target_kind": f"lineage_program_{namespace.replace('-', '_')}",
            "program_suffix": suffix,
            "portal_url": f"{portal_url_for_address(root_id)}&program_item={item_id}",
        })
        if resolved["exists"] and not context.get("for_content"):
            _program_item(resolved)
        return resolved

    parts = folder_files.file_parts(suffix) if root_id.startswith(("resident_", "lineage_")) else None
    if parts is not None:
        return _folder_file(service, clean_address, root_id, parts, str(context.get("actor") or ""))
    return canonical_resolution(
        indexed_content.resolve_indexed_resource_address(
            str(address or "").strip(),
            actor=str(context.get("actor") or ""),
            resource_service=service,
        )
    )


def _folder_root(resolved: dict[str, Any]):
    root_id = str(resolved["root_id"])
    if resolved["resource_type"] == "lineage":
        return folder_files.lineage_folder(root_id)
    return folder_files.resident_folder(root_id, resolved.get("record") or {})


def _folder_file(service: "ResourceService", address: str, root_id: str, parts: tuple[str, ...], actor: str):
    """A file in a Resident Folder or Lineage Folder: readable by whoever may read the Resident or Lineage."""

    from .. import indexed_content

    resolved = canonical_resolution(
        indexed_content.resolve_indexed_resource_address(root_id, actor=actor, resource_service=service)
    )
    attributes = (resolved.get("record") or {}).get("attributes") or {}
    if resolved["resource_type"] == "lineage":
        owner = str(attributes.get("created_by") or "") if society().is_personal_lineage(attributes) else ""
    else:
        owner = str(attributes.get("personal_owner_id") or "")
    # Before any file is touched, so a denied read looks like a missing one.
    if not society().file_reaches(actor, root_id, write=False, owner=owner):
        raise KeyError(address)
    resolved["address"] = address
    # Portal-managed folders keep their dot and credential paths out of reach.
    return folder_files.describe(resolved, _folder_root(resolved), parts, hide=True)


def _program_item(resolved):
    payload = society().lineage_program_projection(resolved["root_id"], resolved["program_suffix"])
    item = payload["item"]
    resolved["exists"] = item is not None
    if item is not None:
        resolved["title"] = str(item.get("title") or payload["item_id"])
        resolved["summary"] = str(item.get("kind") or payload["namespace"])
    return payload


def _read_content(resolved: dict[str, Any], **context: Any):

    # ResourceService has already authorized this root address.  SocietyService
    # owns only the bounded content projection and deliberately receives no
    # second resource lookup that could recurse into ResourceService.
    resource_id = str(resolved.get("root_id") or "").strip()
    resource_type = str(resolved.get("resource_type") or "").strip()
    if resolved.get("target_kind") in {"file", "directory"}:
        return folder_files.read_content(resolved, _folder_root(resolved), max_bytes=context.get("max_bytes") or 4 * 1024 * 1024)
    if resolved.get("program_suffix"):
        if not resolved.get("exists"):
            raise KeyError(resolved["address"])
        payload = _program_item(resolved)
        if payload["item"] is None:
            raise KeyError(resolved["address"])
    elif resource_type == "resident":
        payload = society().resident_projection(resource_id)
    elif resource_type == "lineage":
        payload = society().lineage_projection(resource_id)
    elif resource_type == "family":
        payload = society().family_projection(resource_id)
    else:
        raise ValueError(f"{resource_type} resources expose no byte content")
    data = canonical_json(payload).encode("utf-8")
    max_bytes = max(1, int(context.get("max_bytes") or 4 * 1024 * 1024))
    if len(data) > max_bytes:
        raise ValueError(
            f"{resource_type} resource projection exceeds max_bytes"
        )
    return (
        data,
        "application/json",
        {
            **resolved,
            "content_schema": str(payload.get("schema") or ""),
        },
    )


def install_resolver(service: "ResourceService") -> None:
    workspace.install_resolver(service)
    def resolve(address: object, **context: Any):
        return _resolution(service, address, **context)

    def read_range(resolved: dict[str, Any], *, start: int, end: int, **_context: Any):
        if resolved.get("target_kind") != "file":
            raise ValueError(f"{resolved.get('address')} has no byte range")
        return folder_files.read_content_range(resolved, _folder_root(resolved), start=start, end=end)

    def list_files(resolved, *, cursor=None, limit=200, **_context):
        return folder_files.list_files(resolved, _folder_root(resolved), cursor=cursor, limit=limit)

    service.register_resolver(
        sorted(READABLE_TYPES),
        resolve,
        read_content=_read_content,
        read_content_range=read_range,
        list_files=list_files,
    )


def install_mutation_provider(service: "ResourceService") -> None:
    def unregister_workspace_resource(resource_id, *, actor, authorize, preserve_files=False):
        return society().unregister_workspace(
            resource_id, actor=actor, authorize=authorize, preserve_files=preserve_files)

    workspace.install_mutation_provider(service, unregister_workspace=unregister_workspace_resource)
    from management_portal.hatg import isa_client
    from management_portal.hatg.contracts import InstructionError
    from ..deleted_identity_boundary import deleted_resource_keys

    def unregister(resource_id, *, actor="", **_context):
        kind = resource_id.partition('_')[0]
        field = f'{kind}_id'
        read = 'GetResident' if kind == 'resident' else 'GetLineage'
        try:
            resource = isa_client.call(actor, read, {field: resource_id})[kind]
            if not deleted_resource_keys([(kind, resource_id)]):
                if kind == 'resident':
                    service_ports().release_resident(actor=actor, resident_id=resource_id, lineage_id=resource['lineage_id'])
                else:
                    isa_client.call(actor, 'DeleteLineage', {field: resource_id}, key=f'resource-unregister:{resource_id}')
                if not deleted_resource_keys([(kind, resource_id)]):
                    raise RuntimeError(f'{resource_id}: 删除尚未完成')
        except InstructionError as exc:
            if exc.code != 'instruction.not_found' or exc.details.get('reason') == 'no_permit':
                raise
        return canonical_record(resource_id, {"deleted": True})

    service.register_mutation_provider(["lineage", "resident"], unregister=unregister,
                                       owner_managed_unregistration=True)
