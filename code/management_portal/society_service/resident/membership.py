"""Resolve registered Resident membership for graph mutation locking."""
from management_portal.hatg.contracts import invalid, not_found

from . import catalog as resident_catalog


def resident_aggregate_lineage_id(resident_id: object) -> str:
    """Resolve graph membership for operations that also change topology."""

    clean_id = str(resident_id or "").strip()
    if not clean_id:
        raise ValueError("resident_id is required for Resident mutation locking")
    try:
        return resident_catalog.get_catalog().target(clean_id).lineage_id
    except KeyError as exc:
        raise KeyError(
            f"Resident mutation locking requires a registered Resident: {clean_id}"
        ) from exc


def lineage_of_resident(resident_id: str) -> str:
    clean = str(resident_id or "").strip().lower()
    if not clean.startswith("resident_"):
        raise invalid(f"不是 Resident ID：{resident_id}")
    try:
        return resident_aggregate_lineage_id(clean)
    except KeyError:
        raise not_found(f"Resident 不存在：{clean}") from None
