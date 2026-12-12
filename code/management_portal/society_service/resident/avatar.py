from __future__ import annotations

import logging
import re
import secrets

from management_portal.identity.avatar_store import SPRITE_RARITIES, AvatarSubjects

__all__ = ["SPRITE_RARITIES", "ResidentAvatarSubjects", "get_avatar", "get_avatars", "get_existing_avatar", "resident_avatar_store"]

SCHEMA = "tfi.resident-avatar"


def _draw_sprite() -> int:
    if secrets.randbelow(100) == 0:
        rarity = "SSSR"
    else:
        roll = secrets.randbelow(100)
        rarity = "R" if roll < 75 else "SR" if roll < 95 else "SSR"
    return secrets.choice([i for i, value in enumerate(SPRITE_RARITIES) if value == rarity])


class ResidentAvatarSubjects(AvatarSubjects):
    """A Resident draws a random sprite on its first read; UpdateResident may change it."""

    schema = SCHEMA
    identity_field = "resident_id"

    def check(self, resident_id: str) -> str:
        if not isinstance(resident_id, str) or not re.fullmatch(r"resident_[0-9a-f]{12}", resident_id):
            raise ValueError("Invalid Resident avatar identity")
        return resident_id

    def address(self, resident_id: str) -> dict[str, str]:
        return {"resident": resident_id}


def resident_avatar_store():
    from management_portal.identity.avatar_database import DatabaseAvatarStore
    return DatabaseAvatarStore(ResidentAvatarSubjects(), "resident",
                               default_sprite=_draw_sprite, persist_default=True)


def get_avatar(resident_id: str) -> dict[str, object] | None:
    try:
        return resident_avatar_store().get(resident_id)
    except (OSError, ValueError):
        logging.getLogger(__name__).warning("Resident avatar binding unavailable for %s", resident_id)
        return None


def get_avatars(resident_ids) -> dict[str, dict[str, object] | None]:
    """Batch existing bindings, leaving first-use allocation to the locked owner."""
    ids = list(dict.fromkeys(resident_ids))
    bindings = {}
    if len(ids) > 1:
        try:
            bindings = resident_avatar_store().display_many(ids)
        except (OSError, ValueError):
            # Isolate invalid identities as on a single read.
            pass
    result = {}
    for rid in ids:
        avatar = bindings.get(rid, {}).get("avatar")
        result[rid] = avatar if avatar is not None else get_avatar(rid)
    return result


def get_existing_avatar(resident_id: str) -> dict[str, object] | None:
    try:
        return resident_avatar_store().get_existing(resident_id)
    except (OSError, ValueError):
        logging.getLogger(__name__).warning("Resident avatar binding unavailable for %s", resident_id)
        return None


def projection_fields(avatar: dict[str, object] | None) -> dict[str, object]:
    """The avatar fields merged into run and conversation entries, which have
    their own ``kind`` and ``url``: a sprite, or ``avatar_url`` of an upload."""

    if not avatar:
        return {}
    if avatar.get("kind") == "upload":
        return {"avatar_url": avatar["url"]}
    return {"sprite_index": avatar["sprite_index"], "sprite_rarity": avatar["sprite_rarity"]}
