"""A personal AMA is its owner's: a rule of personal AMAs, kept by Society (decision_bd5217d08c09).

A personal AMA — its Lineage, its Residents and Families, the Workspaces in
its folder — reaches its owner User, that User's AMA Residents and the
Portal itself. Its owner may also lend a specific action on a specific
resource with a temporary credential; the live credential is honoured with
the permission system on or off. With it on, the scheme also judges what
the rule lets through. Everyone else sees it as not found.

Everyone may deliver a message to an AMA's Resident (DeliverMessage); the
sender gets the receipt of its own message and nothing of the Conversation.

An AMA Resident stands for its owner: ``owner_of`` names that User, and the
permission system judges the Resident as the owner (decision_b820faf42218 §5.5).
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping

from .engine import DENY, PERMIT, Engine, Entry, Grants
from .runtime_ports import ResidentDescriptors, resource_facts

_DESCRIPTORS: ResidentDescriptors | None = None
# A Resident's owner is fixed when it is registered, so a registered Resident's answer is kept.
_OWNERS: dict[int, tuple[str, str]] = {}
_KEPT = 20000


class NotFound(KeyError):
    """What the rule keeps from someone: it does not exist for them."""

    def __init__(self, resource_id: object) -> None:
        super().__init__(f"{str(resource_id or '').strip()} not found")


def _descriptors():
    global _DESCRIPTORS
    if _DESCRIPTORS is None:
        _DESCRIPTORS = resource_facts().descriptors()
    return _DESCRIPTORS


def owner_of(principal_id: object) -> str:
    """The User a personal AMA Resident belongs to (its registered ``personal_owner_id``), or ""."""
    principal = str(principal_id or "").strip()
    if not principal.startswith("resident_"):
        return ""
    owners = _OWNERS
    slot = hash(principal) % _KEPT
    entry = owners.get(slot)
    if entry and entry[0] == principal:
        return entry[1]
    try:
        record = _descriptors().get(principal)
    except (KeyError, ValueError):
        return ""
    owner = str((record.get("attributes") or {}).get("personal_owner_id") or "").strip()
    owners[slot] = (principal, owner)
    return owner


def owners_of(principals: Iterable[object]) -> dict[str, str]:
    """``{principal: owner}`` for the personal AMA Residents among ``principals``, read together (``owner_of`` for many)."""
    owners = _OWNERS
    wanted = {str(item or "").strip() for item in principals}
    known = {}
    missing = []
    for item in wanted:
        if item.startswith("resident_"):
            entry = owners.get(hash(item) % _KEPT)
            if entry and entry[0] == item:
                known[item] = entry[1]
            else:
                missing.append(item)
    if missing:
        attributes = _descriptors().attributes_for_records(
            {"resource_type": "resident", "resource_id": item} for item in missing)
        for item, found in attributes.items():
            owner = str(found.get("personal_owner_id") or "").strip()
            known[item] = owner
            owners[hash(item) % _KEPT] = (item, owner)
    return {item: owner for item, owner in known.items() if owner}


def readonly_owners_of(principals: Iterable[object]) -> dict[str, str]:
    """Read current AMA ownership through the descriptor owner's cold snapshot."""
    wanted = {str(item or "").strip() for item in principals
              if str(item or "").strip().startswith("resident_")}
    if not wanted:
        return {}

    found = {}
    for record in resource_facts().readonly_residents():
        principal = record["resource_id"]
        owner = str((record.get("attributes") or {}).get("personal_owner_id") or "").strip()
        if principal in wanted and owner:
            found[principal] = owner
    return found


def forget() -> None:
    """Drop the owners kept (tests that reuse Resident IDs)."""
    global _OWNERS
    _OWNERS = {}


def party(principal_id: object) -> str:
    """Who ``principal_id`` acts as: the owner of an AMA Resident, otherwise itself."""
    principal = str(principal_id or "").strip()
    return owner_of(principal) or principal


def same_party(first: object, second: object) -> bool:
    """Whether two principals act as the same User: one is the other's AMA Resident, or both are that User's."""
    one, other = party(first).casefold(), party(second).casefold()
    return bool(one) and one == other


def acts_for(actor: object, owner: object) -> bool:
    """Whether ``actor`` is the User ``owner``, one of that User's AMA Residents, or the Portal itself."""
    actor_id, owner_id = str(actor or "").strip(), str(owner or "").strip()
    if actor_id == "portal":
        return True
    return bool(owner_id) and same_party(actor_id, owner_id)


def reaches(actor: object, owner: object, resource_id: str = "", *, action: str = "ReadResource") -> bool:
    """Owner access, or the owner's live delegation of ``action`` on this exact resource.

    Callers checking an operation pass its A element (the instruction's
    relevant slot), not a generic read check. Omitting the resource retains
    the owner-only boundary. The caller's identity is never replaced.
    """
    if not str(owner or "").strip() or acts_for(actor, owner):
        return True
    return bool(resource_id) and not hidden(actor, {resource_id: owner}, action=action)


def hidden(actor: object, owners: Mapping[str, object], *, action: str = "ReadResource") -> set[str]:
    """Of the resources ``owners`` (ID -> personal AMA owner), those the rule keeps from ``actor``."""
    reached: dict[str, bool] = {}
    kept: dict[str, str] = {}
    for resource_id, owner in owners.items():
        key = str(owner or "").strip()
        if key not in reached:
            reached[key] = not key or acts_for(actor, key)
        if not reached[key]:
            kept[resource_id] = key
    if not kept:
        return set()
    from management_portal.permission_system import active

    _scheme, engine, _instance = active().current()
    delegated = delegated_ids(engine, principal=str(actor or "").strip(), owners=kept, action=action)
    return set(kept) - delegated


def delegated_ids(engine: Engine, *, principal: str, owners: Mapping[str, str], action: str) -> set[str]:
    """Exact resources their owners lent to this principal for this action.

    A private resource's visibility cannot come from an administrator, a
    group grant, an ancestor resource or a recipient's onward loan. Only
    temporary rows addressed to this principal (or its represented User)
    and issued by that resource's owner qualify. Current deny rows still
    apply. Reading grants checks the instance version on every call, and
    expiry is checked even when those grants are cached.
    """
    if not principal or not owners or not action:
        return set()

    _path, grants, paths = engine.grants(principal, owners)
    now = engine.clock()
    recipients = {principal, owner_of(principal)} - {""}
    candidates = [entry for entry in grants.entries
                  if entry.effect == PERMIT and entry.expires_at is not None and not entry.disabled
                  and entry.live(now) and entry.issued_by and entry.p in recipients and entry.r in owners]
    if not candidates:
        return set()
    issuers = owners_of(entry.issued_by for entry in candidates)
    loans: dict[str, list[Entry]] = {}
    for entry in candidates:
        if (issuers.get(entry.issued_by) or entry.issued_by).casefold() == owners[entry.r].casefold():
            loans.setdefault(entry.r, []).append(entry)
    denies = [entry for entry in grants.entries if entry.effect == DENY and not entry.disabled]
    a_path = engine.a_path(action)
    # Even in a batch containing both parent and child, a loan for the parent
    # must not open the child. Resource ancestry is still used for deny rows.
    return {resource for resource, entries in loans.items()
            if Grants([*entries, *denies], engine.a_path)
            .decide(a_path, paths[resource], now).allowed}
