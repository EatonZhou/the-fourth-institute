"""The reasoning effort a Provider picks when a Resident leaves Effort on default.

A Resident whose Effort is "default" sends no effort; the Provider then
chooses one for the model, and Portal has no way to ask which beforehand.
Claude Code, for one, records the effort of every request in its session
transcript, and the turn's usage carries it as ``reasoningEffort``.

When such a turn ends, the Worker marks the usage with the model the request
named and that the effort was the Provider's choice.  The ExecutionService
keeps the latest choice per account route and model, and the runtime catalog
offers it as ``default_efforts_by_model`` where the Provider declares none,
so Resident Settings shows "medium (default)" instead of an unnamed default.
The value is what the last such turn ran with: it follows the Provider's own
default when the Provider changes it, one turn later.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from management_common.portal.database import _database_schema
from psycopg.types.json import Jsonb


def mark_provider_default(usage: Mapping[str, Any], *, model: str) -> dict[str, Any]:
    """The usage of a turn that requested no effort, naming the effort the Provider chose."""

    marked = dict(usage)
    if not str(marked.get("reasoningEffort") or "").strip() or not str(model or "").strip():
        return marked
    marked["providerDefaultEffort"] = {
        "model": str(model).strip(),
        "effort": str(marked["reasoningEffort"]).strip(),
    }
    return marked


def record(changes: Any, result: Mapping[str, Any]) -> bool:
    """Keep the default effort an ended turn ran with; whether it changed."""

    with changes.connect() as connection:
        changed = record_in(connection, result)
        connection.commit()
        return changed


def record_in(connection: Any, result: Mapping[str, Any]) -> bool:
    usage = result.get("usage") if isinstance(result.get("usage"), Mapping) else {}
    observed = usage.get("providerDefaultEffort")
    route_id = str(result.get("backend_route_id") or "").strip()
    if not isinstance(observed, Mapping) or not route_id:
        return False
    model = str(observed.get("model") or "").strip()
    effort = str(observed.get("effort") or "").strip()
    if not model or not effort:
        return False
    table = f'"{_database_schema("execution_accounts")}".registrations'
    return bool(connection.execute(
        f"UPDATE {table} SET observed_default_efforts = observed_default_efforts || %s "
        "WHERE provider=%s AND route_id=%s AND observed_default_efforts->>%s IS DISTINCT FROM %s",
        (Jsonb({model: effort}), result.get("provider"), route_id, model, effort),
    ).rowcount)


def _observed(changes, route_ids):
    if not any(route_ids):
        return {}
    with changes.connect() as connection:
        rows = connection.execute(
            f'SELECT provider, route_id, observed_default_efforts FROM "{_database_schema("execution_accounts")}".registrations '
            'WHERE route_id=ANY(%s)', (route_ids,),
        ).fetchall()
    return {(row["provider"], row["route_id"]): row["observed_default_efforts"] for row in rows}


def _fill(catalog: dict[str, Any], observed: Mapping[str, str]) -> None:
    declared = catalog.get("default_efforts_by_model")
    defaults = dict(declared) if isinstance(declared, Mapping) else {}
    offered = catalog.get("efforts_by_model") if isinstance(catalog.get("efforts_by_model"), Mapping) else {}
    for model, effort in observed.items():
        # A declared default wins; an effort the model does not offer could not be saved back.
        if not defaults.get(model) and effort in (offered.get(model) or []):
            defaults[model] = effort
    if defaults:
        catalog["default_efforts_by_model"] = defaults


def apply(changes: Any, catalog: dict[str, Any]) -> dict[str, Any]:
    """The runtime catalog, with the observed default efforts of its routes."""

    routes = [(catalog.get("provider") or catalog.get("backend"), catalog)]
    for backend in catalog.get("backends") or []:
        routes.extend((backend.get("backend"), route) for route in backend.get("routes") or [])
    observed = _observed(changes, [route.get("backend_route_id") or "" for _, route in routes])
    for provider, route in routes:
        efforts = observed.get((provider, route.get("backend_route_id")))
        if efforts:
            _fill(route, efforts)
    return catalog
