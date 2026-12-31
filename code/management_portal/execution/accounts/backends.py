"""Which AI backend each execution account and model API belongs to.

ExecutionService keeps accounts and model APIs; an AI backend is the resource
identity of one credential.  A subscription or service account is a backend
of its own; a model API and every ``api_profile`` route calling it share one.
The backend records live with ResourceService (``aibackend_store``); this
module is the only place that says which key an account or API has.
"""
from __future__ import annotations

import re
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


# The decision elements that stand for using and for managing a backend, by what the caller named.
ACCOUNT_ELEMENTS = ("CheckProviderAccount", "UpdateProviderAccount")
API_ELEMENTS = ("CompleteChat", "UpdateModelApi")


def access(actor: str, keys: Iterable[str], *, registered: bool = True) -> dict[str, dict[str, Any]]:
    """What ``actor`` may do with the backend of each key: ``aibackend_id``, ``use``, ``manage`` and,
    for those who manage it, its ``use_scope``.

    Identity creation belongs to registration and explicit reconciliation.
    A missing registered identity cannot confer access.
    """
    from management_portal import permission_system

    keys = list(dict.fromkeys(keys))
    if not keys:
        return {}
    records = aibackend_store.by_keys(keys)
    requests = []
    found = {}
    selected = {}
    for key in keys:
        record = records.get(key)
        if record is None:
            if registered and not key.endswith(":"):
                found[key] = {"use": False, "manage": False}
            continue
        use, manage = API_ELEMENTS if key.startswith("api:") else ACCOUNT_ELEMENTS
        backend = record["resource_id"]
        selected[key] = record
        requests.extend(((use, backend), (manage, backend)))
    decisions = iter(permission_system.element_decisions(actor, requests))
    for key, record in selected.items():
        allowed = {"aibackend_id": record["resource_id"], "use": next(decisions), "manage": next(decisions)}
        if allowed["manage"]:
            allowed["use_scope"] = list(record.get("grantees") or [])
        found[key] = allowed
    return found


def _bindings(keys):
    records = aibackend_store.by_keys(keys.values())
    return {identifier: {"aibackend": records[key]["resource_id"]}
            for identifier, key in keys.items() if key in records}


def account_backends(account_ids: Iterable[str], arguments: Mapping[str, Any] | None = None) -> dict[str, dict[str, str]]:
    del arguments
    return _bindings({row["account_id"]: aibackend_store.registration_key(row)
                      for row in registration_store.backend_registrations(account_ids)})


def api_backends(api_ids: Iterable[str], arguments: Mapping[str, Any] | None = None) -> dict[str, dict[str, str]]:
    del arguments
    return _bindings({api_id: aibackend_store.api_key(api_id) for api_id in model_api_store.registered_ids(api_ids)})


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
    api_rows = [row for row in shown if row.get("details_scope") == "model_api"]
    metadata = model_api_store.home_metadata([row["billing_account_id"] for row in api_rows])
    for row in api_rows:
        api_id = row["billing_account_id"]
        api = metadata.get(api_id, {})
        official_openai = (api.get("base_url") or "").rstrip("/") == "https://api.openai.com/v1"
        name = (api.get("label") or "").strip()
        if not name and re.fullmatch(r"api-[0-9a-f]{24}", api_id):
            provider = "OpenAI" if official_openai else api.get("provider")
            if provider:
                name = f"{provider} · {api_id[-6:]}"
        row["label"] = name or api_id
        if official_openai:
            row["balance"] = {**(row.get("balance") or {}),
                              "billing_url": "https://platform.openai.com/settings/organization/billing/credit-grants"}
            row["organization_credits"] = True
    return shown


def route_backend(provider: str, route_id: str) -> dict[str, Any] | None:
    """The backend of the account a Provider route names, or None when the route names no account with a backend."""
    if provider == "provider_api":
        key = aibackend_store.api_key(route_id) if route_id in _api_ids() else ""
    else:
        row = next((row for row in registration_store.registrations(provider) if row["route_id"] == route_id), None)
        key = aibackend_store.registration_key(row) if row else ""
    if not key:
        return None
    if key.endswith(":"):
        raise RuntimeError("已登记的执行账号缺少 AI 接入标识")
    backend = aibackend_store.by_key(key)
    if backend is None:
        raise RuntimeError("已登记的执行账号缺少 AI 接入权限记录，请先修复账号登记")
    return backend


def _use_decisions(principal, records):
    from management_portal import permission_system

    ids = list(dict.fromkeys(r["resource_id"] for r in records))
    decisions = permission_system.element_decisions(principal, [(ACCOUNT_ELEMENTS[0], key) for key in ids])
    return dict(zip(ids, decisions, strict=True))


def may_use(principal: str, provider: str, route_id: str) -> tuple[bool, dict[str, Any] | None]:
    """Whether ``principal`` may run model calls on the account ``route_id`` names, and that account's backend.

    A route that names no registered account (a Provider's built-in identity) has no backend and is not judged here.
    """
    backend = route_backend(provider, route_id)
    if backend is None:
        return True, None
    return _use_decisions(principal, [backend])[backend["resource_id"]], backend


def usable(principal: str, accounts: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Only built-in identities can lack a registered backend."""
    rows = list(accounts)
    if not rows:
        return []
    registrations = registration_store.backend_registrations(str(r.get("account_id") or "") for r in rows)
    keys = {r["account_id"]: aibackend_store.registration_key(r) for r in registrations}
    records = aibackend_store.by_keys(keys.values())
    allowed = _use_decisions(principal, records.values())
    return [dict(row) for row in rows
            if (key := keys.get(row.get("account_id"))) is None
            or key in records and allowed[records[key]["resource_id"]]]


def offered(principal: str, catalog: Mapping[str, Any]) -> dict[str, Any]:
    """A runtime catalog whose selectable routes are the accounts ``principal`` may run model calls on."""
    catalog = dict(catalog)
    if not catalog.get("backends"):
        return catalog
    routes = [route for backend in catalog["backends"] for route in backend.get("routes") or []]
    allowed = {account["account_id"] for account in usable(principal, routes)}
    backends = []
    for backend in catalog["backends"]:
        routes = [route for route in backend.get("routes") or []
                  if not route.get("account_id") or route["account_id"] in allowed]
        entry = {**backend, "routes": routes}
        if entry.get("recommended_route") and not any(
            route.get("backend_route_id") == entry["recommended_route"] for route in routes
        ):
            entry["recommended_route"] = None
        backends.append(entry)
    catalog["backends"] = backends
    return catalog
