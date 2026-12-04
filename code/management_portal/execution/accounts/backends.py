"""Which AI backend each execution account and model API belongs to.

ExecutionService keeps accounts and model APIs; an AI backend is the resource
identity of one credential.  A subscription or service account is a backend
of its own; a model API and every ``api_profile`` route calling it share one.
The backend records live with ResourceService (``aibackend_store``); this
module is the only place that says which key an account or API has.
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping

from management_portal.resources import aibackend_store

from . import registration_store
from ..providers import model_api_store


def _api_ids() -> set[str]:
    return {item["id"] for item, _version in model_api_store.apis()}


def wanted() -> dict[str, str]:
    """Every backend the current registrations and model APIs call for: key -> title."""
    found = {aibackend_store.api_key(api_id): api_id for api_id in _api_ids()}
    for row in registration_store.registrations():
        key = aibackend_store.registration_key(row)
        found.setdefault(key, key.split(":", 1)[1])
    return found


def reconcile() -> dict[str, str]:
    """Give every account and model API its backend and forget the backends of deleted ones."""
    return aibackend_store.reconcile(wanted())


def account_registered(row: Mapping[str, Any], actor: str, use_scope: Iterable[str] = ()) -> dict[str, Any]:
    """A new account: its own backend, registered by ``actor``, or the backend of the model API it calls."""
    return aibackend_store.ensure(aibackend_store.registration_key(row), actor=actor, grantees=use_scope)


def api_registered(api_id: str, actor: str, use_scope: Iterable[str] = ()) -> dict[str, Any]:
    return aibackend_store.ensure(aibackend_store.api_key(api_id), actor=actor, grantees=use_scope)


def account_deleted(row: Mapping[str, Any]) -> None:
    if row.get("kind") != "api_profile":
        aibackend_store.remove(aibackend_store.account_key(row["account_id"]))


def api_deleted(api_id: str) -> None:
    aibackend_store.remove(aibackend_store.api_key(api_id))


def backend_id(key: str) -> str:
    """The backend standing for ``key``.  One that reconciliation has not reached yet is made here, so a
    decision about an account is never skipped for want of the object to judge."""
    return (aibackend_store.by_key(key) or aibackend_store.ensure(key, grantees=(aibackend_store.EVERYONE,)))["resource_id"]


# The decision elements that stand for using and for managing a backend, by what the caller named.
ACCOUNT_ELEMENTS = ("CheckProviderAccount", "UpdateProviderAccount")
API_ELEMENTS = ("CompleteChat", "UpdateModelApi")


def access(actor: str, keys: Iterable[str], *, registered: bool = True) -> dict[str, dict[str, Any]]:
    """What ``actor`` may do with the backend of each key: ``aibackend_id``, ``use``, ``manage`` and,
    for those who manage it, its ``use_scope``.

    ``registered`` says the keys come from current registrations, so a backend
    reconciliation has not reached yet is made; otherwise a key without a
    backend is left out.
    """
    from management_portal import permission_system

    records = {record["key"]: record for record in aibackend_store.backends()}
    found = {}
    for key in dict.fromkeys(keys):
        record = records.get(key)
        if record is None:
            if not registered or key.endswith(":"):
                # A registration that names no model API stands for no backend.
                continue
            record = aibackend_store.ensure(key, grantees=(aibackend_store.EVERYONE,))
        use, manage = API_ELEMENTS if key.startswith("api:") else ACCOUNT_ELEMENTS
        backend = record["resource_id"]
        allowed = {"aibackend_id": backend,
                   "use": permission_system.allows_elements(actor, [(use, backend)]),
                   "manage": permission_system.allows_elements(actor, [(manage, backend)])}
        if allowed["manage"]:
            allowed["use_scope"] = list(record.get("grantees") or [])
        found[key] = allowed
    return found


def account_backends(account_ids: Iterable[str], arguments: Mapping[str, Any] | None = None) -> dict[str, dict[str, str]]:
    """The backend of each registered account, for decision slots that name an account."""
    del arguments
    found = {}
    for account_id in dict.fromkeys(account_ids):
        row = registration_store.registration(account_id)
        if row is not None:
            found[account_id] = {"aibackend": backend_id(aibackend_store.registration_key(row))}
    return found


def api_backends(api_ids: Iterable[str], arguments: Mapping[str, Any] | None = None) -> dict[str, dict[str, str]]:
    """The backend of each registered model API, for decision slots that name a model API."""
    del arguments
    registered = _api_ids()
    return {api_id: {"aibackend": backend_id(aibackend_store.api_key(api_id))}
            for api_id in dict.fromkeys(api_ids) if api_id in registered}


def home_rows(actor: str, rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The Home account rows ``actor`` may use or manage, each with what it may do (``aibackend``).

    A Home row is one subscription account, or one model API with the routes
    billed to it.  A row that names no backend is shown as it is.
    """
    rows = [dict(row) for row in rows]

    def key(row: Mapping[str, Any]) -> str:
        if row.get("details_scope") == "model_api":
            return aibackend_store.api_key(str(row.get("billing_account_id") or ""))
        return aibackend_store.account_key(str(row.get("account_id") or ""))

    allowed = access(actor, (key(row) for row in rows), registered=False)
    shown = []
    for row in rows:
        found = allowed.get(key(row))
        if found is None:
            shown.append(row)
        elif found["use"] or found["manage"]:
            shown.append({**row, "aibackend": found})
    return shown
