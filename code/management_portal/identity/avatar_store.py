"""Avatars of Users, Residents, Lineages and Projects.

An avatar is one of the 42 ocean sprites or an uploaded PNG of at most 256 px.
Records and image bytes are in PostgreSQL (``avatar_database``). Image URLs
carry their content hashes.
"""
from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import urlencode

from .avatar_image import MAX_IMAGE_BYTES, MAX_JSON_BYTES, SPRITE_RARITIES, normalized_image, sprite

UPLOAD_PURPOSE = "avatar"
_VERSION = re.compile(r"[0-9a-f]{64}")


class AvatarSubjects:
    """How one subject kind is named: its validation, identity and image address.

    Records and image bytes live in PostgreSQL (``avatar_database``); this class
    only knows the subjects. ``schema`` and ``identity_field`` name the record
    format a database row is presented in.
    """

    schema = ""
    identity_field = ""

    def check(self, subject: str) -> str:
        """Validate the subject, raising ValueError (or PermissionError for Users)."""
        raise NotImplementedError

    def identity(self, subject: str) -> str:
        return subject

    def address(self, subject: str) -> dict[str, str]:
        raise NotImplementedError

    def avatar(self, subject: str, record: Any) -> dict[str, Any]:
        """The avatar a stored record stands for, with its image URL."""
        if not isinstance(record, dict) or record.get(self.identity_field) != self.identity(subject):
            raise ValueError("Invalid avatar record")
        kind = record.get("kind", "sprite")
        if kind == "sprite":
            return sprite(record.get("sprite_index"))
        version = record.get("version")
        if kind != "upload" or not isinstance(version, str) or not _VERSION.fullmatch(version):
            raise ValueError("Invalid avatar version")
        query = urlencode({**self.address(subject), "v": version})
        return {"kind": "upload", "version": version, "url": "/api/account/avatar/image?" + query}


SCOPE_SCHEMA = "tfi.scope-avatar"
SCOPE_KINDS = ("lineage", "project")


def scope_subject(kind: str, object_id: str) -> str:
    """``lineage:<lineage_id>`` or ``project:<project_id>``."""

    if kind == "lineage":
        if not re.fullmatch(r"lineage_[0-9a-f]{12}", str(object_id or "")):
            raise ValueError("Invalid Lineage avatar identity")
    elif kind == "project":
        if not isinstance(object_id, str) or not object_id or object_id != object_id.strip() \
                or len(object_id) > 200 or any(ord(char) < 32 for char in object_id):
            raise ValueError("Invalid Project avatar identity")
    else:
        raise ValueError("Avatar scope must be a Lineage or Project")
    return f"{kind}:{object_id}"


class ScopeAvatarSubjects(AvatarSubjects):
    """Lineage and Project avatars; without one the Menu shows the title's first letter."""

    schema = SCOPE_SCHEMA
    identity_field = "subject"

    def identity(self, subject: str) -> str:
        kind, _, object_id = str(subject).partition(":")
        return scope_subject(kind, object_id)

    def check(self, subject: str) -> str:
        return self.identity(subject)

    def address(self, subject: str) -> dict[str, str]:
        kind, _, object_id = self.identity(subject).partition(":")
        return {kind: object_id}


def scope_avatar_store():
    from management_portal.identity.avatar_database import DatabaseAvatarStore
    return DatabaseAvatarStore(ScopeAvatarSubjects(), "scope")


def get_scope_avatars(kind: str, object_ids) -> dict[str, dict[str, Any] | None]:
    """Read public bindings for an already authorized set. No image bytes."""
    subjects = {}
    for object_id in object_ids:
        try:
            subjects[scope_subject(kind, object_id)] = object_id
        except ValueError:
            logging.getLogger(__name__).warning("%s avatar identity unavailable", kind)
    if not subjects:
        return {}
    try:
        rows = scope_avatar_store().display_many(subjects)
    except (OSError, ValueError):
        logging.getLogger(__name__).warning("%s avatar bindings unavailable", kind)
        return {}
    return {object_id: rows.get(subject, {}).get("avatar") for subject, object_id in subjects.items()}


def get_scope_avatar(kind: str, object_id: str) -> dict[str, Any] | None:
    try:
        return scope_avatar_store().read(scope_subject(kind, object_id))
    except (OSError, ValueError):
        logging.getLogger(__name__).warning("%s avatar unavailable for %s", kind, object_id)
        return None
