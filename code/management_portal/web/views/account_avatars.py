"""Avatar settings and public read projections for signed-in Portal principals."""

from management_common.principal.principal_core import actor_principal
from management_portal.identity import avatar_store, user_avatar
from management_portal.society_service.resident import avatar as resident_avatar
from management_portal.web.personal_ama import public_entry_title


def settings(actor: str) -> dict:
    if not actor:
        raise PermissionError("Authenticated User required")
    if actor_principal(actor).kind == "resident":
        return {"avatar": resident_avatar.get_existing_avatar(actor), "sprites": []}
    return {
        "avatar": user_avatar.get_user_avatar(actor),
        "sprites": [user_avatar.sprite(i) for i in range(len(user_avatar.SPRITE_RARITIES))],
    }


def principal(target: str) -> dict:
    kind = actor_principal(target).kind
    if kind == "user":
        return {"avatar": user_avatar.get_user_avatar(target)}
    if kind != "resident":
        raise ValueError("Avatar principal must be a User or Resident")
    result = {"avatar": resident_avatar.get_existing_avatar(target)}
    title = public_entry_title(target)
    if title:
        result["title"] = title
    return result


def scope(kind: str, target: str) -> dict:
    subject = avatar_store.scope_subject(kind, target)
    return {"avatar": avatar_store.scope_avatar_store().read(subject)}


def image(kind: str, target: str, version: str) -> bytes:
    if kind == "user":
        return user_avatar.user_avatar_store().image(target, version)
    if kind == "resident":
        return resident_avatar.resident_avatar_store().image(target, version)
    subject = avatar_store.scope_subject(kind, target)
    return avatar_store.scope_avatar_store().image(subject, version)
