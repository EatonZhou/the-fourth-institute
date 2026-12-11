"""One deduplicated usage snapshot per environment/user, separate from status."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from ...runtime import status_cache_store as shared; from . import usage_snapshot_codec as codec
from ...runtime.shared_state import atomic_replace_json

_entries: dict = {}


def _path(source: Path, key: str) -> Path:
    name = shared.identity(key)[0]
    return source.with_suffix(".usage") / (hashlib.sha256(name.encode()).hexdigest() + ".json")


def _load(path: Path) -> tuple[str, dict]:
    global _entries
    stat = path.stat()
    signature = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
    cached = _entries.get(path)
    if cached and cached[0] == signature:
        return cached[1]
    with path.open(encoding="utf-8") as handle:
        stat = os.fstat(handle.fileno())
        signature = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
        document = json.load(handle)
    if not isinstance(document, dict):
        raise ValueError("Invalid usage snapshot")
    result = (document["key"], codec.decode(document))
    # Publish an immutable cache generation. Concurrent misses may replace
    # each other's memoized entries; the file signature validates every hit.
    entries = _entries.copy()
    entries.pop(path, None)
    if len(entries) >= 16:
        del entries[next(iter(entries))]
    entries[path] = (signature, result)
    _entries = entries
    return result


def read(source: Path, key: str) -> dict:
    try:
        stored_key, entry = _load(_path(source, key))
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return {}
    return entry if stored_key == key else {}


def _rank(key: str, entry: dict) -> tuple:
    payload = entry.get("payload") or {}
    return (shared.identity(key)[1], float(payload.get("snapshot_version") or 0),
            float(entry.get("stored_at") or 0), float(entry.get("next_refresh_at") or 0))


def write(source: Path, key: str, entry: dict) -> None:
    path = _path(source, key)
    document = codec.encode(key, entry)
    with shared.locked(path):
        try:
            previous_key, previous = _load(path)
        except (FileNotFoundError, ValueError, KeyError, TypeError, IndexError):
            previous_key, previous = "", {}
        # Another worker may have completed a full refresh since the caller read.
        # A newer partial summary (one account's native usage unreadable) is
        # current data and may replace it; the version check below orders them.
        if (previous_key == key and (previous.get("payload") or {}).get("status") == "ok"
                and (entry.get("payload") or {}).get("status") in {"loading", "error", "unavailable"}):
            return
        # Retaining the same data version may shorten the retry deadline after a
        # failure. Scheduling metadata must not prevent that state from saving.
        if previous_key and _rank(previous_key, previous)[:2] > _rank(key, entry)[:2]:
            return
        from management_common.file.retention import cache_file
        from management_common.directory.cleanup_store import DirectoryPendingCleanup
        try:
            with cache_file(path, group='usage'):
                atomic_replace_json(path, document, indent=None, sort_keys=False)
        except DirectoryPendingCleanup:
            return
