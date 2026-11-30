"""Shared test fixtures for resource index backend."""

from __future__ import annotations
from management_portal.resources import resource_index_records


def _record(
    resource_id: str,
    resource_type: str,
    *,
    adapter: str = "test",
    title: str = "Resource",
    facets: tuple[str, ...] = (),
    attributes: dict | None = None,
    terms: tuple[str, ...] = (),
    modified_at: str = "2026-07-22T12:00:00+08:00",
) -> dict:
    return resource_index_records.resource_record(
        resource_id=resource_id,
        resource_type=resource_type,
        title=title,
        summary="Summary",
        adapter=adapter,
        path=f"/tmp/{resource_id}.json",
        modified_at=modified_at,
        facets=facets,
        attributes=attributes or {},
        search_terms=terms,
        url=f"/{resource_id}",
    )
