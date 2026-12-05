"""The stored Lineage aggregate: its canonical reads, change scopes, Program authority and manager check.

Code that reads or guards a Lineage uses this module; the Lineage operation
modules (``lineage_state`` and those built on it) edit the aggregate, and
``lineage_domain`` owns the runtime entry points.
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator

from management_common.portal.paths import path as portal_path

from .. import business_fact_views, invariant_locks; from . import access_policy as lineage_access_policy, catalog as lineage_catalog, execution_authority as lineage_execution_authority, state_domains as lineage_state_domains
from ..errors import LineageConflictError
from .access_policy import actor_can_manage_lineage as _actor_can_manage_lineage
from .values import _text


DATA_ROOT = portal_path("features") / "lineage_data"


def lineage_catalog_store() -> lineage_catalog.LineageCatalog:
    return lineage_catalog.get_catalog()


@contextmanager
def lineage_scope(
    lineage_id: str,
    *,
    operation: str = "",
) -> Iterator[None]:
    """One Lineage operation; its deferred effects run after it ends (no lock)."""

    with invariant_locks.lineage_scope(lineage_id, operation=operation):
        yield


@contextmanager
def execution_authority(lineage_id: str) -> Iterator[None]:
    with lineage_execution_authority.execution_authority(lineage_id):
        yield

@contextmanager
def execution_authorities(
    lineage_ids: list[str] | set[str] | tuple[str, ...],
) -> Iterator[None]:
    with lineage_execution_authority.execution_authorities(lineage_ids):
        yield


def read_lineage_state(lineage_id: str) -> dict[str, Any]:
    """Read the canonical aggregate without re-entering ResourceService."""

    catalog = lineage_catalog_store()
    try:
        payload, runtime_state = catalog.get_state(lineage_id)
    except KeyError:
        raise KeyError("Lineage not found")
    try:
        runtime_state = lineage_state_domains.validate_runtime_state(
            runtime_state,
            definition=payload,
        )
    except ValueError as exc:
        raise ValueError("Lineage runtime state does not match current contract") from exc
    # The snapshot was read for this call alone, so it is merged in place.
    return lineage_state_domains.merge_validated_runtime_state(payload, runtime_state)


def read_lineage(lineage_id: str, *, actor: str, include_runtime: bool = False) -> dict[str, Any]:
    if lineage_deletion_record(lineage_id):
        raise LineageConflictError("Lineage deletion is in progress")
    if include_runtime:
        payload = read_lineage_state(lineage_id)
    else:
        try:
            payload = lineage_catalog_store().get(lineage_id)
            for field in lineage_state_domains.OPTIONAL_DEFINITION_COLLECTION_FIELDS:
                payload.setdefault(field, [])
        except KeyError:
            raise KeyError("Lineage not found") from None
    payload = business_fact_views.canonical_view(
        payload,
        resource_id=lineage_id,
        actor=_text(actor, 120),
    )
    return payload


def lineage_deletion_record(lineage_id: str) -> dict[str, Any]:
    from management_common.state import deletions
    with lineage_catalog_store().state_store.database.read_current() as conn:
        return deletions.get(conn, "lineage", lineage_id) or {}


def ensure_manager(lineage: dict[str, Any], actor: str) -> None:
    if not _actor_can_manage_lineage(lineage, actor):
        raise lineage_access_policy.lineage_refusal(lineage)
