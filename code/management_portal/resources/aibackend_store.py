"""AI backend resources: the identity, registrant and use scope of each credential.

An AI backend is one credential and billing identity that model calls can run
on.  Its ``key`` names what it stands for: ``account:<account_id>`` for a
subscription or service account, ``api:<api_id>`` for a model API together
with every execution route that calls it.  ExecutionService keeps accounts
and model APIs; this store only gives each of them a resource identity, so
the permission system can say who manages and who may use it.

``grantees`` is the use scope: the principals that may run model calls on the
backend, each a User, Resident, Lineage or Project ID, or ``EVERYONE`` (every
User and every Resident).  The permission system reads it as the ``grantees`` relation and writes the
entries; the manager needs no grantee of its own.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

from management_common.resource.identity import get_resource_type_registry
from management_portal.permission_system.scheme.vocabulary import EVERYONE

from .registry_store import announce_registry_changes, get_registry_store

RESOURCE_TYPE = COLLECTION = "aibackend"


def account_key(account_id: str) -> str:
    return f"account:{account_id}"


def api_key(api_id: str) -> str:
    return f"api:{api_id}"


def registration_key(registration: Mapping[str, Any]) -> str:
    """The backend an account registration belongs to: its model API when it calls one, else itself."""
    if registration.get("kind") == "api_profile":
        return api_key(str((registration.get("config") or {}).get("api_id") or ""))
    return account_key(str(registration.get("account_id") or ""))


def backends() -> list[dict[str, Any]]:
    return sorted(get_registry_store().documents(COLLECTION).values(), key=lambda item: item["resource_id"])


def get(resource_id: str) -> dict[str, Any]:
    get_resource_type_registry().validate(resource_id, RESOURCE_TYPE)
    record = get_registry_store().get(COLLECTION, resource_id)
    if record is None:
        raise KeyError(resource_id)
    return record


def by_key(key: str) -> dict[str, Any] | None:
    return next((record for record in get_registry_store().documents(COLLECTION).values() if record.get("key") == key), None)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sync(record: Mapping[str, Any], connection: Any) -> None:
    from management_portal import permission_system

    permission_system.sync_resource(record, resource_type=RESOURCE_TYPE, connection=connection)


def ensure(key: str, *, title: str = "", actor: str = "", grantees: Iterable[str] = (EVERYONE,)) -> dict[str, Any]:
    """The backend standing for ``key``, created when it does not exist yet.

    ``actor`` is the authenticated caller that registered the account or
    model API; it becomes the registrant.  An existing backend is returned
    as it is: its registrant and use scope never change here.
    """
    if not key or key.endswith(":"):
        raise ValueError("An AI backend needs the account or model API it stands for")
    created = None
    with get_registry_store().writer(COLLECTION) as writer:
        records = writer.documents(COLLECTION)
        current = next((record for record in records.values() if record.get("key") == key), None)
        if current is not None:
            return current
        from management_portal import permission_system

        now = _now()
        created = {"resource_id": get_resource_type_registry().new_id(RESOURCE_TYPE, records),
                   "resource_type": RESOURCE_TYPE, "key": key, "title": title or key.split(":", 1)[1],
                   **(permission_system.creation_fields(actor) if actor else {}),
                   "grantees": sorted(dict.fromkeys(grantees)), "version": 1, "created_at": now, "updated_at": now}
        writer.put(COLLECTION, created["resource_id"], created)
        _sync(created, writer.connection)
    announce_registry_changes(COLLECTION, {created["resource_id"]: "created"}, resource_type=RESOURCE_TYPE)
    return created


def remove(key: str) -> str:
    """Forget the backend standing for ``key``; returns its ID, or "" when there was none."""
    with get_registry_store().writer(COLLECTION) as writer:
        current = next((record for record in writer.documents(COLLECTION).values() if record.get("key") == key), None)
        if current is None:
            return ""
        writer.delete(COLLECTION, current["resource_id"])
        _sync({**current, "status": "deleted"}, writer.connection)
    announce_registry_changes(COLLECTION, {current["resource_id"]: "deleted"}, resource_type=RESOURCE_TYPE)
    return current["resource_id"]


def reconcile(wanted: Mapping[str, str]) -> dict[str, str]:
    """Make the backends match ``wanted`` (key -> title): missing ones are created, orphans forgotten.

    A backend created here has no registrant and is open to everyone: it
    stands for an account or model API that was already serving everyone
    before it had a resource identity.  Returns key -> backend ID.
    """
    known = {record["key"]: record["resource_id"] for record in backends()}
    for key in sorted(set(known) - set(wanted)):
        remove(key)
    return {key: known.get(key) or ensure(key, title=title)["resource_id"] for key, title in sorted(wanted.items())}


def permission_record(record: Mapping[str, Any]) -> dict[str, Any]:
    return {key: record[key] for key in ("resource_id", "created_by", "created_for", "grantees") if key in record}
