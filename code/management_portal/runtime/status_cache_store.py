"""Bounded snapshots for one Web process. No cache is a source of truth."""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Hashable
from threading import Lock


class PublishedSnapshots:
    """Readers borrow a complete entry without waiting for a writer.

    Builders run under the publication lock. Only merge already collected
    data here. Once published, entries and their children are read-only.
    """

    def __init__(self, limit: int = 128):
        if limit < 1:
            raise ValueError("Snapshot capacity must be positive")
        self._limit = limit
        self._entries = OrderedDict()
        self._lock = Lock()

    def read(self, key: Hashable) -> dict:
        return self._entries.get(key, {})

    def update(self, key: Hashable, merge: Callable[[dict], dict]) -> dict:
        with self._lock:
            previous = self.read(key)
            entry = merge(previous)
            if entry is not previous:
                self._entries[key] = entry
                self._entries.move_to_end(key)
                if len(self._entries) > self._limit:
                    self._entries.popitem(last=False)
            return entry
