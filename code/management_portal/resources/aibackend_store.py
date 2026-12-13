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

from management_common.clock import utc_now_offset_auto
from management_common.location_records import located_record
from typing import Any, Iterable, Mapping

from management_common.resource.identity import get_resource_type_registry
from management_common.principal.principal_core import EVERYONE

from .registry_store import announce_registry_changes, collection_table, get_registry_store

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


def by_keys(keys: Iterable[str]) -> dict[str, dict[str, Any]]:
    """Look up just the requested backend identities in the current transaction."""
    wanted = list(dict.fromkeys(keys))
    if not wanted:
        return {}
    with get_registry_store().database.read_current() as connection:
        rows = connection.execute(
            f"SELECT DISTINCT ON (document_json->>'key') document_json FROM {collection_table(COLLECTION)} "
            "WHERE collection=%s AND document_json->>'key'=ANY(%s) "
            "ORDER BY document_json->>'key', document_id", (COLLECTION, wanted),
        )
        return {row["document_json"]["key"]: located_record(row["document_json"]) for row in rows}


def by_key(key: str) -> dict[str, Any] | None:
    return by_keys([key]).get(key)


def _sync(record: Mapping[str, Any], connection: Any) -> None:
    from management_portal import permission_system

    permission_system.sync_resource(record, resource_type=RESOURCE_TYPE, connection=connection)


def ensure(key: str, *, title: str = "", actor: str = "", grantees: Iterable[str] = ()) -> dict[str, Any]:
    """The backend standing for ``key``, created when it does not exist yet.

    ``actor`` is the authenticated caller that registered the account or
    model API; it becomes the registrant.  ``grantees`` is the use scope the
    new backend starts with: nobody but those who manage it unless given.
    An existing backend is returned as it is: its registrant and use scope
    never change here.
    """
    if not key or key.endswith(":"):
        raise ValueError("An AI backend needs the account or model API it stands for")
    created = None
    store = get_registry_store()
    with store.writer(COLLECTION) as writer:
        current = by_key(key)
        if current is not None:
            return current
        from management_portal import permission_system

        now = utc_now_offset_auto()
        created = {"resource_id": get_resource_type_registry().new_id(RESOURCE_TYPE, store.ids(COLLECTION)),
                   "resource_type": RESOURCE_TYPE, "key": key, "title": title or key.split(":", 1)[1],
                   **(permission_system.creation_fields(actor) if actor else {}),
                   "grantees": sorted(dict.fromkeys(grantees)), "version": 1, "created_at": now, "updated_at": now}
        writer.put(COLLECTION, created["resource_id"], created)
        _sync(created, writer.connection)
    announce_registry_changes(COLLECTION, {created["resource_id"]: "created"}, resource_type=RESOURCE_TYPE)
    return created


def normalize_grantees(values: Iterable[Any]) -> list[str]:
    """A use scope as it is saved: ``EVERYONE``, or the IDs of existing Users, Residents, Lineages and Projects."""
    from management_portal.permission_system.categories import accounts
    from management_portal.permission_system.requests import resource_type

    from . import project_registry

    found = []
    projects = None
    for value in values:
        grantee = value.strip() if isinstance(value, str) else ""
        if grantee == EVERYONE or resource_type(grantee) in {"resident", "lineage"}:
            found.append(grantee)
            continue
        if projects is None:
            projects = {str(project.get("id") or "") for project in project_registry.projects()}
        if not grantee or not (accounts().is_configured(grantee) or grantee in projects):
            raise ValueError(f"使用范围只能包含“所有人”（{EVERYONE}）或已有的 User、Resident、Lineage、Project：{value!r}")
        found.append(grantee)
    return sorted(dict.fromkeys(found))


def set_grantees(resource_id: str, grantees: Iterable[Any]) -> dict[str, Any]:
    """Replace the use scope of a backend; an unchanged scope writes nothing."""
    wanted = normalize_grantees(grantees)
    with get_registry_store().writer(COLLECTION) as writer:
        current = writer.get(COLLECTION, resource_id)
        if current is None:
            raise KeyError(resource_id)
        if current.get("grantees", []) == wanted:
            return current
        record = {**current, "grantees": wanted, "version": current["version"] + 1, "updated_at": utc_now_offset_auto()}
        writer.put(COLLECTION, resource_id, record)
        _sync(record, writer.connection)
    announce_registry_changes(COLLECTION, {resource_id: "updated"}, resource_type=RESOURCE_TYPE)
    return record


def remove(key: str) -> str:
    """Forget the backend standing for ``key``; returns its ID, or "" when there was none."""
    with get_registry_store().writer(COLLECTION) as writer:
        current = by_key(key)
        if current is None:
            return ""
        writer.delete(COLLECTION, current["resource_id"])
        from management_portal import permission_system
        permission_system.unregister_resources([current["resource_id"]], connection=writer.connection)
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
    return {key: known.get(key) or ensure(key, title=title, grantees=(EVERYONE,))["resource_id"]
            for key, title in sorted(wanted.items())}
