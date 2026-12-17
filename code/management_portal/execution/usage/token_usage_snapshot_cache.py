"""Publish projections of the usage ledger independently of status probes."""
from __future__ import annotations

from ...runtime.status_cache_store import PublishedSnapshots


class UsageSnapshots:
    def __init__(self, limit: int = 16):
        self._snapshots = PublishedSnapshots(limit)

    def read(self, key: str) -> dict:
        return self._snapshots.read(key)

    def publish(self, key: str, entry: dict) -> dict:
        """Transfer ownership of a completed summary and return the winner."""
        def merge(previous):
            current = previous.get("payload") or {}
            fresh = entry["payload"]
            if current.get("status") in {"ok", "partial"} and fresh.get("status") in {
                "loading", "error", "unavailable",
            }:
                return previous
            if int(current.get("snapshot_version") or 0) > int(fresh.get("snapshot_version") or 0):
                return previous
            # A failed collection keeps the version and shortens the retry
            # delay. A later complete or partial collection may replace it.
            return {**entry, "last_forced_at": max(
                previous.get("last_forced_at") or 0, entry.get("last_forced_at") or 0,
            )}

        return self._snapshots.update(key, merge)
