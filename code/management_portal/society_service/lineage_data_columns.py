"""Column encodings shared by the parts of the Lineage data store."""
from __future__ import annotations

from typing import Any

from management_common.clock import utc_now_iso_millis as now_iso_millis
from management_common.json_columns import json_text
from management_common.location_records import located_record


def json_column(value: object) -> str:
    """Canonical JSON text: sorted keys, no spaces, Unicode kept."""

    return json_text(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def stored_object(raw: object, identity: str) -> dict[str, Any]:
    value = located_record(raw or {})
    if not isinstance(value, dict):
        raise RuntimeError(f"Stored {identity} is not an object")
    return value
