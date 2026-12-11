"""Publish process-local status observations outside the request."""
from __future__ import annotations

from copy import deepcopy
import logging
from _thread import start_new_thread
from time import monotonic


class BackgroundObservation:
    """Keys identify host-owned probes. Concurrent readers share a published value."""

    def __init__(self, name, *, ttl):
        self.name = name
        self.ttl = ttl
        self._samples = [None] * 128
        self._pending = {}

    def read(self, key, probe, *, cold, failed):
        index = hash(key) % len(self._samples)
        slot = self._samples[index]
        saved = slot[1] if slot is not None and slot[0] == key else None
        if saved is None or monotonic() >= saved[0]:
            ticket = object()
            if self._pending.setdefault(key, ticket) is ticket:
                try:
                    start_new_thread(self._collect, (index, key, probe, failed))
                except RuntimeError:
                    self._pending.pop(key, None)
                    return deepcopy(saved[1] if saved else failed)
        return deepcopy(saved[1] if saved else cold)

    def _collect(self, index, key, probe, failed):
        try:
            try:
                result = probe()
            except Exception as exc:
                logging.getLogger(__name__).warning("%s failed (%s)", self.name, type(exc).__name__)
                result = failed
            self._samples[index] = key, (monotonic() + self.ttl, result)
        finally:
            self._pending.pop(key, None)
