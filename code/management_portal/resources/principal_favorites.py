"""Project and Lineage bookmark labels. Reading never changes preferences."""
from __future__ import annotations

from typing import Any

from management_portal.resources import get_resource_service
from .reference_batch import MAX_ADDRESSES


def project_favorite_statuses(actor: str, payload: dict[str, Any]) -> dict[str, Any]:
    from management_portal.permission_system import readable_ids

    selections = {
        item: item.partition(":")[2] for item in payload.get("favorites", ())
        if item.partition(":")[0] in {"project", "lineage"}
    }
    statuses = {key: {"status": "unavailable"} for key in selections}
    if not selections:
        return {**payload, "favorite_statuses": statuses}
    try:
        readable = readable_ids("ResolveResource", "address", selections.values(), actor=actor)
        service = get_resource_service()
    except (KeyError, PermissionError, ValueError, RuntimeError, OSError):
        return {**payload, "favorite_statuses": statuses}

    pending = []
    for key, identifier in selections.items():
        if identifier in readable:
            pending.append(key)
        else:
            statuses[key] = {"status": "denied"}
    for start in range(0, len(pending), MAX_ADDRESSES):
        chunk = pending[start:start + MAX_ADDRESSES]
        try:
            rows = service.principal_favorites(chunk, actor=actor)["items"]
            for key in chunk:
                if key in rows:
                    statuses[key] = rows[key]
        except (KeyError, PermissionError, ValueError, RuntimeError, OSError):
            # Preserve both the affected bookmarks and other successful batches.
            continue
    return {**payload, "favorite_statuses": statuses}
