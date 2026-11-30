"""Personal Paper bookmarks; read access remains owned by ResourceService."""
from __future__ import annotations

import json
import re
from uuid import uuid4

from management_portal.resources import get_resource_service
from management_portal.identity import presentation_store


def set_resident_collaboration(actor, enabled):
    """Site policy for named archives. Only the site administration instruction calls this."""
    with presentation_store.database().transaction("paper-archive-policy") as db:
        db.execute("""INSERT INTO associations(actor,namespace,association_key,value_json,updated_at)
            VALUES ('@portal','paper-policy','resident-archive-collaboration',%s::jsonb,now())
            ON CONFLICT(actor,namespace,association_key) DO UPDATE
            SET value_json=excluded.value_json,updated_at=excluded.updated_at""",
            (json.dumps({"enabled": enabled, "updated_by": actor}),))
    return {"enabled": enabled}


def _archive_owner(actor, owner, *, named):
    if not actor:
        raise PermissionError("Authenticated caller required")
    if owner is None or owner == actor:
        return actor
    from management_common.principal.principal_core import actor_principal, validate_user_id
    if not named or actor_principal(actor).kind != "resident":
        raise PermissionError("Only named archives support Resident collaboration")
    owner = validate_user_id(owner)
    with presentation_store.database().read() as db:
        row = db.execute("""SELECT value_json FROM associations WHERE actor='@portal'
            AND namespace='paper-policy' AND association_key='resident-archive-collaboration'""").fetchone()
    if not row or row[0].get("enabled") is not True:
        raise PermissionError("Resident archive collaboration is disabled")
    return owner


def archives(actor: str, paper_id: str = "", *, owner=None) -> list[dict]:
    target = _archive_owner(actor, owner, named=True)
    if paper_id and target != actor:
        get_resource_service().get(paper_id, actor=actor)
    with presentation_store.database().read() as connection:
        names = [row[0] for row in connection.execute(
            "SELECT association_key FROM associations WHERE actor=%s AND namespace='paper-archives' ORDER BY association_key",
            (target,),
        )]
        saved = {row[0] for row in connection.execute(
            "SELECT surface FROM favorites WHERE actor=%s AND target_id=%s", (target, paper_id),
        )} if paper_id else set()
    return [{"name": name, "saved": _surface(name) in saved} for name in (["", *names] if target == actor else names)]


def create_archive(actor: str, name: str, *, owner=None):
    target = _archive_owner(actor, owner, named=True)
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
        raise ValueError("Archive name must contain 1–80 characters")
    name = name.strip()
    if not actor:
        raise PermissionError("authenticated actor required")
    with presentation_store.database().transaction("paper-archives:" + target) as connection:
        connection.execute("""INSERT INTO associations(actor,namespace,association_key,value_json,updated_at)
            VALUES (%s,'paper-archives',%s,'{}',now()) ON CONFLICT DO NOTHING""", (target, name))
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
        presentation_store.set_favorite(actor, _surface(archive), paper_id, favorite)
    return {"paper_id": paper_id, "favorite": favorite}


def _tree(connection, actor, archive):
    if not isinstance(archive, str) or not archive:
        raise ValueError("Select a named archive")
    row = connection.execute(
        "SELECT value_json FROM associations WHERE actor=%s AND namespace='paper-archives' AND association_key=%s",
        (actor, archive),
    ).fetchone()
    if not row:
        raise ValueError("Unknown archive")
    value = row[0]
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
    connection.execute(
        "UPDATE associations SET value_json=%s::jsonb, updated_at=now() "
        "WHERE actor=%s AND namespace='paper-archives' AND association_key=%s",
        (json.dumps(tree), actor, archive),
    )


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
