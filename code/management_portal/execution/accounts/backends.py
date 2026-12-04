"""Which AI backend each execution account and model API belongs to.

ExecutionService keeps accounts and model APIs; an AI backend is the resource
identity of one credential.  A subscription or service account is a backend
of its own; a model API and every ``api_profile`` route calling it share one.
The backend records live with ResourceService (``aibackend_store``); this
module is the only place that says which key an account or API has.
"""
from __future__ import annotations

from typing import Any, Mapping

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


def account_registered(row: Mapping[str, Any], actor: str) -> dict[str, Any]:
    """A new account: its own backend, registered by ``actor``, or the backend of the model API it calls."""
    return aibackend_store.ensure(aibackend_store.registration_key(row), actor=actor)


def api_registered(api_id: str, actor: str) -> dict[str, Any]:
    return aibackend_store.ensure(aibackend_store.api_key(api_id), actor=actor)


def account_deleted(row: Mapping[str, Any]) -> None:
    if row.get("kind") != "api_profile":
        aibackend_store.remove(aibackend_store.account_key(row["account_id"]))


def api_deleted(api_id: str) -> None:
    aibackend_store.remove(aibackend_store.api_key(api_id))
