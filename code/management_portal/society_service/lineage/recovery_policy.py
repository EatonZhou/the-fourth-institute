"""Permanent recovery failures require a new, explicitly authorized Event."""
from collections.abc import Iterator

from .primitives import read_event_identity


def recovery_candidates(runtime: dict) -> Iterator[dict]:
    """Read the same eligible work for admission and for transactional quarantine."""
    for wire in runtime.get("event_wires", {}).values():
        for item in wire.get("pending_events", []):
            if not item.get("recovery_blocked"):
                yield item
    for item in runtime.get("expired_deliveries", []):
        if not item.get("recovery_blocked"):
            yield item
    for component in runtime.get("component_states", {}).values():
        for item in component.get("pending_deliveries", {}).values():
            if not item.get("recovery_blocked"):
                yield item


def permanent_error(event: dict) -> str:
    identity = event.get("identity")
    if not identity:
        return "Pending Event has no verified identity; explicit reissue is required"
    try:
        principal = read_event_identity(identity).principal
    except (KeyError, TypeError, ValueError) as exc:
        return f"Pending Event identity is invalid; explicit reissue is required: {exc}"[:500]
    if principal.kind == "resident" and deleted_resident(principal.id):
        return f"Pending Event identity {principal.id} is a deleted Resident; explicit reissue is required"
    return ""


def deleted_resident(resident_id: str) -> bool:
    """Whether the Resident was registered and has since been deleted."""
    from ..state_store import get_lineage_data_store

    return get_lineage_data_store().resident_deletion(resident_id) is not None
