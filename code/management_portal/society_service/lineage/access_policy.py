"""Lineage ownership and authored-item authorization rules.

This module answers from the caller and current records: the personal AMA
rule (``personal_ama``) first, then the permission system. It does not read
or write the Lineage aggregate, so callers choose their own state scope.
"""

from __future__ import annotations

import time

from management_common.principal.principal_core import actor_principal, is_user_or_resident

from typing import Any, Mapping

from management_portal.permission_system import personal_ama

from ...identity import resource_ids as identity_contract; from ..resident import catalog as resident_catalog
from .values import _safe_actor, _text


def actor_can_manage_lineage(
    lineage: Mapping[str, Any], actor: object, *, operation: str = "manage",
) -> bool:
    """A valid identity the personal AMA rule lets through; reading also asks GetLineage."""
    if not actor_can_manage_lineages(actor) or not personal_scope_allows(lineage, actor, operation=operation):
        return False
    if operation == "read":
        from management_portal import permission_system

        return permission_system.allows(str(actor), "GetLineage", {"lineage_id": lineage.get("lineage_id")})
    return True


def personal_scope_allows(lineage, actor, *, operation):
    if is_personal_lineage(lineage):
        from ..resident.access_scope import action_for
        resource_id = str(lineage.get("lineage_id") or "")
        action = "GetLineage" if operation == "read" else "@full" if operation == "manage" else operation
        if operation in {"read", "manage"} and not personal_ama.acts_for(actor, lineage.get("created_by")):
            action = action_for(resource_id, action)
        if not personal_ama.reaches(actor, lineage.get("created_by"), resource_id, action=action):
            return False
    return True


def lineage_refusal(lineage: Mapping[str, Any]) -> Exception:
    """What to raise when ``actor_can_manage_lineage`` refused: someone else's personal AMA is not found."""
    if is_personal_lineage(lineage):
        return personal_ama.NotFound(lineage.get("lineage_id"))
    return PermissionError("需要有效的 Portal 登录身份")


def is_personal_lineage(lineage: Mapping[str, Any]) -> bool:
    return str(lineage.get("lineage_membership") or "").strip().lower() == "personal"


def navigation_leaders(catalog, rows, actor: str) -> dict[str, str]:
    """Link a visible Lineage only to its own, readable Leader.

    Moving a private Resident to a shared graph does not make its Chat
    public. Keep the Lineage itself navigable even without a Chat target.
    """
    leaders = {row["lineage_id"]: row["leader_resident_id"] for row in rows if row.get("leader_resident_id")}
    if not leaders:
        return {}
    records = catalog.leader_records(list(dict.fromkeys(leaders.values())))
    owners = {row["resident_id"]: row.get("personal_owner_id") for row in records
              if leaders.get(row["lineage_id"]) == row["resident_id"]}
    allowed = changeable_ids(actor, owners, "GetResident", "resident_id")
    return {row["lineage_id"]: row["resident_id"] for row in records if row["resident_id"] in allowed}


def changeable_ids(actor: object, owners_by_id: Mapping[str, object], instruction: str, parameter: str) -> set[str]:
    """The resources (ID -> personal AMA owner or "") on which ``instruction`` would pass with ``parameter`` naming them.

    Read payloads report this as ``can_manage`` so pages offer only the
    changes that will be accepted: the personal AMA rule, then the
    permission system (with it off, everyone may).
    """
    from management_portal import permission_system

    from ..resident.access_scope import action_for_parameter
    action = (action_for_parameter(instruction, parameter)
              if any(owner and not personal_ama.acts_for(actor, owner) for owner in owners_by_id.values()) else instruction)
    ids = [str(resource_id) for resource_id, owner in owners_by_id.items()
           if resource_id and personal_ama.reaches(actor, _text(owner, 120), str(resource_id), action=action)]
    return permission_system.permitted_ids(actor, instruction, parameter, ids)


def hidden_private_ids(actor: object, records) -> set[str]:
    """The resource records the personal AMA rule keeps from the actor.

    Resource search and identity reads apply the same rule as the domain: a
    personal Lineage, a Resident with a registered owner, and a Workspace
    inside a personal Lineage's folder are known to that owner and the
    owner's AMA Residents, and unknown to everyone else, with the permission
    system on or off.  Other records are not affected; the permission system
    judges the records shown, all alike.
    """
    from management_portal.resources import timing

    mark = time.perf_counter()
    owners: dict[str, str] = {}
    folders = None
    for record in records:
        attributes = record.get("attributes") or {}
        resource_id = _text(record.get("resource_id"), 80)
        kind = record.get("resource_type")
        if kind == "lineage" and is_personal_lineage(attributes):
            owner = attributes.get("created_by")
        elif kind in {"resident", "family"} and _text(attributes.get("personal_owner_id"), 120):
            owner = attributes.get("personal_owner_id")
        elif kind == "workspace" and _text(attributes.get("path"), 4096):
            folders = personal_folders() if folders is None else folders
            area = personal_area(_text(attributes.get("path"), 4096), folders)
            if area is None:
                continue
            owner = area[2]
        else:
            continue
        owners[resource_id] = _text(owner, 120)
    mark = timing.lap("private_detect", mark)
    if not owners:
        return set()
    hidden = personal_ama.hidden(actor, owners)
    timing.lap("private_owners", mark)
    return hidden


# What reading and writing a file ask: the instructions that read and write files, on the object holding it.
FILE_READ = ("ReadResource", "address")
FILE_WRITE = ("UpdateWorkspaceFile", "address")


def file_reaches(actor: object, resource_id: str, *, write: bool, owner: str = "") -> bool:
    """Whether ReadResource (or, ``write``, UpdateWorkspaceFile) would pass on the object holding a file.

    ``resource_id`` is a Workspace, a personal AMA Lineage whose folder holds
    the file, or an unregistered file or shared folder (its path, which the scheme
    places under its R default node).  ``owner`` is the personal AMA owner
    of a file inside a personal AMA's folder: only that owner and the
    owner's AMA Residents reach it (``personal_ama``).
    """
    from management_portal import permission_system

    actor_id = str(actor or "").strip()
    instruction, parameter = FILE_WRITE if write else FILE_READ
    if not actor_id or not resource_id or not personal_ama.reaches(actor_id, owner, resource_id, action=instruction):
        return False
    return resource_id in permission_system.permitted_ids(actor_id, instruction, parameter, [resource_id])


def workspace_reaches(actor: object, workspace_id: str, *, write: bool, path: str = "") -> bool:
    """Whether the actor may read (or ``write``) a Workspace's files; ``path`` is the file's absolute path."""
    area = personal_area(path, personal_folders()) if path else None
    return file_reaches(actor, workspace_id, write=write, owner=area[2] if area is not None else "")


def workspace_file_address(path: str) -> str:
    """``<workspace_id>/file/<relative path>`` of the deepest registered Workspace holding ``path``, or ""."""
    from pathlib import Path

    found = path_resource(path)
    if found is None or not found[1].startswith("workspace_"):
        return ""
    relative = Path(str(path)).resolve(strict=False).relative_to(found[0]).as_posix()
    return f"{found[1]}/file/{relative}" if relative != "." else ""


def path_resource(path: str, *, shared_roots=()) -> tuple[str, str, str] | None:
    """``(root, resource_id, personal owner)`` of the object an absolute path belongs to, or None.

    The deepest live Workspace or personal AMA Lineage folder holding the
    path; failing both, a folder of ``shared_roots`` stands for itself.
    Links are followed first.
    """
    from pathlib import Path

    from management_portal.resources import get_resource_service

    target = Path(str(path)).resolve(strict=False)
    rows = get_resource_service().workspace_ancestors(str(target))
    area = personal_area(str(target), personal_folders())
    located = [(row["path"], row["workspace_id"]) for row in rows]
    found = [(len(root), root, workspace_id) for root, workspace_id in located]
    if area is not None:
        found.append((len(area[0]), area[0], area[1]))
    if found:
        _, root, resource_id = max(found)
        inside = area is not None and Path(root).is_relative_to(Path(area[0]))
        return root, resource_id, area[2] if inside else ""
    for item in shared_roots:
        root = Path(item).resolve(strict=False)
        if target.is_relative_to(root):
            return str(root), str(root), ""
    return None


def personal_folders() -> list[tuple[str, str, str]]:
    """``(folder, lineage_id, owner)`` of each live personal Lineage, folder fully resolved."""
    from .storage import lineage_folder_for_project
    from ..state_store import get_lineage_data_store

    with get_lineage_data_store().database.read() as connection:
        rows = connection.execute(
            "SELECT lineage_id, project_id, created_by FROM lineages "
            "WHERE lineage_membership='personal'",
        ).fetchall()
    return [(str(lineage_folder_for_project(row["lineage_id"], row["project_id"] or "").resolve(strict=False)),
             row["lineage_id"], _text(row["created_by"], 120))
            for row in rows]


def personal_area(path: str, folders: list[tuple[str, str, str]]) -> tuple[str, str, str] | None:
    """The personal Lineage whose folder holds ``path`` (an absolute path, links followed), if any."""
    from pathlib import Path

    if not folders or not path or not Path(path).is_absolute():
        return None
    clean = Path(path).resolve(strict=False)
    return next((folder for folder in folders if clean.is_relative_to(Path(folder[0]))), None)


def actor_can_manage_lineages(actor: object) -> bool:
    """An active User or a registered, live Resident; the permission system decides the rest."""

    actor_id = _safe_actor(actor)
    try:
        principal = actor_principal(actor_id)
    except ValueError:
        return False
    if principal.kind == "user":
        from management_portal.permission_system.access.portal_access_control import get_portal_access_store

        if not get_portal_access_store().is_active(principal.id):
            return False
    if principal.kind == "resident":
        try:
            resident = resident_catalog.get_catalog().get(actor_id)
        except KeyError:
            return False
        if not resident_catalog.registration_ready(resident):
            return False
    return is_user_or_resident(principal) or (principal.kind == "service" and principal.id == "portal")


def resident_caller_source(member: Mapping[str, Any]) -> str:
    """Require an active Resident identity before checking a target Lineage."""
    source_lineage_id = str(member.get("lineage_id") or "")
    if not source_lineage_id:
        raise PermissionError("调用 Resident 没有有效的 Lineage 身份")
    return source_lineage_id


def canonical_resident_principal(resident_id: str) -> str:
    principal = _text(resident_id, 80).lower()
    if not identity_contract.is_valid_id(principal, "resident"):
        raise PermissionError("HATG Resident Tool 必须绑定规范 resident_* 身份")
    return principal


def authorize_resident_principal(
    lineage_id: str,
    resident_id: str,
    lineage: Mapping[str, Any],
    member: Mapping[str, Any],
    *,
    require_leader: bool = False,
) -> str:
    """Check the current membership against the canonical Resident identity."""
    principal = canonical_resident_principal(resident_id)
    if str(member.get("lineage_id") or "") != lineage_id:
        raise PermissionError("调用 Resident 不属于目标 Lineage")
    if require_leader and principal != _text(lineage.get("leader_resident_id"), 80).lower():
        raise PermissionError("调用 Resident 不是目标 Lineage 的当前 Leader")
    return principal
