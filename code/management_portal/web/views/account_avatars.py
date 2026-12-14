"""Avatar settings and public read projections for signed-in Portal principals."""

import logging

from management_common.principal.principal_core import actor_principal
from management_portal.identity import avatar_store, user_avatar
from management_portal.society_service.resident import avatar as resident_avatar
from management_portal.web.http_errors import failure_frames
from management_portal.web.personal_ama import public_entry_title, public_entry_titles


def settings(actor: str) -> dict:
    if not actor:
        raise PermissionError("Authenticated User required")
    if actor_principal(actor).kind == "resident":
        return {"avatar": resident_avatar.get_existing_avatar(actor), "sprites": []}
    return {
        "avatar": user_avatar.get_user_avatar(actor),
        "sprites": [user_avatar.sprite(i) for i in range(len(user_avatar.SPRITE_RARITIES))],
    }


def principal(target: str, *, include_title: bool = True) -> dict:
    kind = actor_principal(target).kind
    if kind == "user":
        return {"avatar": user_avatar.get_user_avatar(target)}
    if kind != "resident":
        raise ValueError("Avatar principal must be a User or Resident")
    result = {"avatar": resident_avatar.get_existing_avatar(target)}
    title = public_entry_title(target) if include_title else ""
    if title:
        result["title"] = title
    return result


def principals(ids, *, include_title: bool = True):
    if not isinstance(ids, list):
        raise ValueError("ids must be an array of principal IDs")
    groups = {"user": set(), "resident": set()}
    padded_residents = {}
    results = {}
    for target in dict.fromkeys(item for item in ids if isinstance(item, str)):
        try:
            kind = actor_principal(target).kind
        except ValueError:
            continue
        if kind in groups and target == target.strip():
            groups[kind].add(target)
        elif kind == "resident":
            groups[kind].add(target.strip())
            padded_residents[target] = target.strip()
    for kind, group in groups.items():
        selected = list(group)
        for start in range(0, len(selected), 100):
            targets = selected[start:start + 100]
            try:
                store = user_avatar.user_avatar_store() if kind == "user" else resident_avatar.resident_avatar_store()
                items = store.display_many(targets)
                if kind == "resident" and include_title:
                    for target, title in public_entry_titles(targets).items():
                        if target in items and title:
                            items[target]["title"] = title
                results.update(items)
            except Exception as exc:
                # A failed store cannot suppress results from the other subject kind.
                logging.getLogger(__name__).warning("%s avatars unreadable for %d targets: %s; frames=%s", kind,
                                                    len(targets), type(exc).__name__, failure_frames(exc))
                continue
    for raw, target in padded_residents.items():
        if target in results:
            results[raw] = {**results[target], "avatar": None}
    return [results.get(item) if isinstance(item, str) else None for item in ids]


def scope(kind: str, target: str) -> dict:
    subject = avatar_store.scope_subject(kind, target)
    return {"avatar": avatar_store.scope_avatar_store().read(subject)}


def scopes(kind: str, ids: list[str]) -> list:
    if kind not in avatar_store.SCOPE_KINDS or not isinstance(ids, list):
        raise ValueError("invalid scope avatar batch")
    if not ids:
        return []
    selected = list(dict.fromkeys(item for item in ids if isinstance(item, str)))
    bindings = {}
    for start in range(0, len(selected), 100):
        bindings.update(avatar_store.get_scope_avatars(kind, selected[start:start + 100]))
    if not bindings:
        raise ValueError("no valid scope avatar identities")
    return [{"avatar": bindings[target]} if isinstance(target, str) and target in bindings else None for target in ids]


def image(kind: str, target: str, version: str) -> bytes:
    if kind == "user":
        return user_avatar.user_avatar_store().image(target, version)
    if kind == "resident":
        return resident_avatar.resident_avatar_store().image(target, version)
    subject = avatar_store.scope_subject(kind, target)
    return avatar_store.scope_avatar_store().image(subject, version)
