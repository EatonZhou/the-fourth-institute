"""Personal Paper bookmarks; read access remains owned by ResourceService."""
from __future__ import annotations

import json
import re
from uuid import uuid4

from management_portal.resources import get_resource_service
from management_portal.identity import presentation_store


def archives(actor: str, paper_id: str = "") -> list[dict]:
    with presentation_store.database().read() as connection:
        names = [row[0] for row in connection.execute(
            "SELECT association_key FROM associations WHERE actor=%s AND namespace='paper-archives' ORDER BY association_key",
            (actor,),
        )]
        saved = {row[0] for row in connection.execute(
            "SELECT surface FROM favorites WHERE actor=%s AND target_id=%s", (actor, paper_id),
        )} if paper_id else set()
    return [{"name": name, "saved": _surface(name) in saved} for name in ["", *names]]


def create_archive(actor: str, name: str):
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
        raise ValueError("Archive name must contain 1–80 characters")
    name = name.strip()
    if not actor:
        raise PermissionError("authenticated actor required")
    with presentation_store.database().transaction("paper-archives:" + actor) as connection:
        connection.execute("""INSERT INTO associations(actor,namespace,association_key,value_json,updated_at)
            VALUES (%s,'paper-archives',%s,'{}',now()) ON CONFLICT DO NOTHING""", (actor, name))
    return {"name": name}


def _surface(name):
    return "paper:" + name if name else "paper"


def favorite_ids(actor: str, archive: str = "") -> list[str]:
    if not str(actor or "").strip():
        return []
    return presentation_store.favorite_ids(actor.strip(), _surface(archive))


def set_favorite(actor: str, paper_id: str, favorite: bool, archive: str = '') -> dict:
    actor = str(actor or "").strip()
    if not actor:
        raise PermissionError("authenticated actor required")
    if not isinstance(paper_id, str) or not re.fullmatch(r"paper_[0-9a-f]{12}", paper_id):
        raise ValueError("valid paper_id required")
    if type(favorite) is not bool:
        raise ValueError("favorite must be a boolean")
    if not isinstance(archive, str):
        raise ValueError("Invalid archive")
    if favorite:
        get_resource_service().get(paper_id, actor=actor)
    if archive:
        _update_membership(actor, archive, paper_id, favorite)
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


def archive_tree(actor, archive):
    with presentation_store.database().read() as connection:
        return _tree(connection, actor, archive)


def _save_tree(connection, actor, archive, tree):
    connection.execute(
        "UPDATE associations SET value_json=%s::jsonb, updated_at=now() "
        "WHERE actor=%s AND namespace='paper-archives' AND association_key=%s",
        (json.dumps(tree), actor, archive),
    )


def _require_folder(tree, folder_id):
    if folder_id != "" and not any(folder["id"] == folder_id for folder in tree["folders"]):
        raise ValueError("Unknown archive folder")


def create_folder(actor, archive, parent_id, name):
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
        raise ValueError("Folder name must contain 1–80 characters")
    name = name.strip()
    with presentation_store.database().transaction("paper-archives:" + actor) as connection:
        tree = _tree(connection, actor, archive)
        _require_folder(tree, parent_id)
        for folder in tree["folders"]:
            if folder["parent_id"] == parent_id and folder["name"] == name:
                return folder
        folder = {"id": uuid4().hex, "parent_id": parent_id, "name": name}
        tree["folders"].append(folder)
        _save_tree(connection, actor, archive, tree)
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


def place_paper(actor, archive, paper_id, folder_id):
    if not isinstance(folder_id, str):
        raise ValueError("folder_id required")
    if not isinstance(paper_id, str) or not re.fullmatch(r"paper_[0-9a-f]{12}", paper_id):
        raise ValueError("valid paper_id required")
    get_resource_service().get(paper_id, actor=actor)
    _update_membership(actor, archive, paper_id, True, folder_id)
    return {"paper_id": paper_id, "folder_id": folder_id}
