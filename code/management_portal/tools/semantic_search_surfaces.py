"""Semantic search surfaces and the Residents that serve them.

Each surface (Paper, Knowledge, WALL …) has the Resident that the application
target ``semantic_search:<surface>`` names.  Every active Portal user may invoke it.
"""
from __future__ import annotations

from .search_scopes import RESOURCE_SCOPES, SEARCH_SURFACES

SURFACES = frozenset(SEARCH_SURFACES)
INVOKE_POLICY = "active_portal_users"


def canonical_surface(value: object) -> str:
    surface = str(value or "").strip()
    if surface not in SURFACES:
        raise ValueError("unsupported semantic search surface")
    return surface


def search_binding(surface: object) -> dict[str, str]:
    """Configured Resident for this semantic search surface."""

    from . import application_targets

    surface = canonical_surface(surface)
    holder = application_targets.search_resident(surface)
    return {
        "surface": surface,
        "lineage_id": holder["lineage_id"],
        "resident_id": holder["resident_id"],
        "invoke_policy": INVOKE_POLICY,
    }
