"""Resolve ordinary shared Lineages using the Resource page taxonomy."""
from __future__ import annotations

from management_portal.resource_pages import CHAT_TYPES
from .service_ports import service_ports
from .portal import KNOWLEDGE_ENTRY_TYPES

RESOURCE_PAGE_TYPES = frozenset(CHAT_TYPES) - {"knowledge"}


def resource_lineage_scope(resource_type: str) -> str:
    kind = str(resource_type or "").strip().lower()
    if kind in KNOWLEDGE_ENTRY_TYPES:
        kind = "knowledge"
    elif kind not in RESOURCE_PAGE_TYPES:
        raise ValueError(f"Unsupported Resource page type: {resource_type!r}")
    return f"resource-chat:{kind}"


def resolve_resource_lineage(*, actor: str, resource_type: str) -> str:
    return service_ports().resolve_application_lineage(
        actor=actor, application=resource_lineage_scope(resource_type),
    )
