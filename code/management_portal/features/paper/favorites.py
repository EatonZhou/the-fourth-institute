"""Personal Paper bookmarks; read access remains owned by ResourceService."""
from __future__ import annotations

import re
from uuid import uuid4

from management_portal.resources import get_resource_service
from management_portal.identity import presentation_store


_COLLABORATION = "resident-archive-collaboration"


def _collaboration_enabled():
    with presentation_store.database().read() as db:
        policy = presentation_store.association_value(db, "@portal", "paper-policy", _COLLABORATION)
    return bool(policy and policy.get("enabled") is True)


def collaboration_status(actor):
    return {"enabled": _collaboration_enabled()}


def set_resident_collaboration(actor, enabled):
    if type(enabled) is not bool:
        raise ValueError("enabled 必须是布尔值")
    with presentation_store.database().transaction("paper-archive-policy") as db:
        presentation_store.write_association(db, "@portal", "paper-policy", _COLLABORATION,
                                             {"enabled": enabled, "updated_by": actor})
    return {"enabled": enabled}


FEATURE_SWITCHES = {_COLLABORATION: (collaboration_status, set_resident_collaboration)}


def _archive_owner(actor, owner, *, named):
    if not actor:
        raise PermissionError("Authenticated caller required")
    if owner is None or owner == actor:
        return actor
    from management_common.principal.principal_core import actor_principal, validate_user_id
    if not named or actor_principal(actor).kind != "resident":
        raise PermissionError("Only named archives support Resident collaboration")
    owner = validate_user_id(owner)
    from management_portal import permission_system

    if not _collaboration_enabled():
        raise PermissionError("Resident archive collaboration is disabled")
    # A platform setting enables the feature. Only the target User's own
    # authorization can delegate control of their private archive structure.
    if not permission_system.enforcement_enabled() or not permission_system.allows_roles(actor, [("@admin", owner)]):
        raise PermissionError("管理他人的论文档案需要目标用户的管理权限")
    return owner


def archives(actor: str, paper_id: str = "", *, owner=None) -> list[dict]:
    target = _archive_owner(actor, owner, named=True)
    if paper_id and target != actor:
        get_resource_service().get(paper_id, actor=actor)
    with presentation_store.database().read() as connection:
        names = presentation_store.association_keys(connection, target, "paper-archives")
        saved = presentation_store.favorite_surfaces(connection, target, paper_id) if paper_id else set()
    return [{"name": name, "saved": _surface(name) in saved} for name in (["", *names] if target == actor else names)]


def create_archive(actor: str, name: str, *, owner=None):
    target = _archive_owner(actor, owner, named=True)
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
        raise ValueError("Archive name must contain 1–80 characters")
    name = name.strip()
    with presentation_store.database().transaction("paper-archives:" + target) as connection:
        presentation_store.write_association(connection, target, "paper-archives", name, {}, mode="create")
    return {"name": name}


def _surface(name):
    return "paper:" + name if name else "paper"


def favorite_ids(actor: str, archive: str = "", *, owner=None) -> list[str]:
    if not str(actor or "").strip():
        return []
    return presentation_store.favorite_ids(_archive_owner(actor, owner, named=bool(archive)), _surface(archive))


def set_favorite(actor: str, paper_id: str, favorite: bool, archive: str = '', *, owner=None) -> dict:
    actor = str(actor or "").strip()
    if not actor:
        raise PermissionError("authenticated actor required")
    if not isinstance(paper_id, str) or not re.fullmatch(r"paper_[0-9a-f]{12}", paper_id):
        raise ValueError("valid paper_id required")
    if type(favorite) is not bool:
        raise ValueError("favorite must be a boolean")
    if not isinstance(archive, str):
        raise ValueError("Invalid archive")
    target = _archive_owner(actor, owner, named=bool(archive))
    if favorite or target != actor:
        get_resource_service().get(paper_id, actor=actor)
    if archive:
        _update_membership(target, archive, paper_id, favorite)
    else:
        presentation_store.set_favorite(actor, _surface(archive), paper_id, favorite, return_ids=False)
    return {"paper_id": paper_id, "favorite": favorite}


def _tree(connection, actor, archive):
    if not isinstance(archive, str) or not archive:
        raise ValueError("Select a named archive")
    value = presentation_store.association_value(connection, actor, "paper-archives", archive)
    if value is None:
        raise ValueError("Unknown archive")
    return {"folders": value.get("folders", []), "placements": value.get("placements", {})}


def archive_tree(actor, archive, *, owner=None):
    target = _archive_owner(actor, owner, named=bool(archive))
    with presentation_store.database().read() as connection:
        tree = _tree(connection, target, archive)
    if target != actor and tree["placements"]:
        from .search import resource_index_papers_by_ids
        placements = tree["placements"]
        tree["placements"] = {p["id"]: placements[p["id"]] for p in resource_index_papers_by_ids(placements, actor=actor)}
    return tree


def _save_tree(connection, actor, archive, tree):
    presentation_store.write_association(connection, actor, "paper-archives", archive, tree, mode="update")


def _require_folder(tree, folder_id):
    if folder_id != "" and not any(folder["id"] == folder_id for folder in tree["folders"]):
        raise ValueError("Unknown archive folder")


def create_folder(actor, archive, parent_id, name, *, owner=None):
    target = _archive_owner(actor, owner, named=bool(archive))
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
        raise ValueError("Folder name must contain 1–80 characters")
    name = name.strip()
    with presentation_store.database().transaction("paper-archives:" + target) as connection:
        tree = _tree(connection, target, archive)
        _require_folder(tree, parent_id)
        for folder in tree["folders"]:
            if folder["parent_id"] == parent_id and folder["name"] == name:
                return folder
        folder = {"id": uuid4().hex, "parent_id": parent_id, "name": name}
        tree["folders"].append(folder)
        _save_tree(connection, target, archive, tree)
    return folder


def _update_membership(actor, archive, paper_id, favorite, folder_id=None):
    with presentation_store.database().transaction("paper-archives:" + actor) as connection:
        tree = _tree(connection, actor, archive)
        if folder_id is not None:
            _require_folder(tree, folder_id)
        presentation_store.write_favorite(connection, actor, _surface(archive), paper_id, favorite)
        placements = tree["placements"]
        if folder_id:
            placements[paper_id] = folder_id
        elif not favorite or folder_id == "":
            placements.pop(paper_id, None)
        else:
            return
        _save_tree(connection, actor, archive, tree)


def place_paper(actor, archive, paper_id, folder_id, *, owner=None):
    target = _archive_owner(actor, owner, named=bool(archive))
    if not isinstance(folder_id, str):
        raise ValueError("folder_id required")
    if not isinstance(paper_id, str) or not re.fullmatch(r"paper_[0-9a-f]{12}", paper_id):
        raise ValueError("valid paper_id required")
    get_resource_service().get(paper_id, actor=actor)
    _update_membership(target, archive, paper_id, True, folder_id)
    return {"paper_id": paper_id, "folder_id": folder_id}
