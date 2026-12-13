"""Shared execution and disposition fence for an Effect activation."""
import hashlib
from contextlib import contextmanager

from ..state_store import get_lineage_data_store


def _activation_key(database, lineage_id, activation_key):
    return int.from_bytes(hashlib.sha256(
        f"{database.schema}:effect-activation:{lineage_id}:{activation_key}".encode()
    ).digest()[:8], "big", signed=True)


@contextmanager
def activation_guard(lineage_id: str, activation_key: str):
    """One activation may execute or be disposed, never both.

    A session lock on a separate autocommit connection is released on process
    death. No transaction or Lineage definition lock spans external work.
    """
    database = get_lineage_data_store().database
    key = _activation_key(database, lineage_id, activation_key)
    with database.advisory_lock(key, blocking=False) as acquired:
        yield acquired


def has_unknown_calls(record: dict) -> bool:
    return any(call.get("status") in {"executing", "unresolved"}
               for call in (record.get("calls") or {}).values())
