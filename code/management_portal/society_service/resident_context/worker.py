"""Mechanical Resident discovery work inside SocietyService.

Dev and Release share this data, so a lease in it lets one SocietyService at
a time sync the catalog, detect changes and submit tasks; another takes over when it stops.  No AI
runs here: summaries are written by the ``resident-summary`` duty holder.
"""
from __future__ import annotations

import logging
import os
import socket
import threading
import time
from typing import Any

from .service import ResidentContext, resident_context

LEASE_TTL_SECONDS = 270.0
LEASE_RENEW_SECONDS = 30.0
_LOG = logging.getLogger(__name__)


class ResidentContextWorker:
    def __init__(self, context: ResidentContext | None = None, *, holder: str = "") -> None:
        self._context = context
        if not holder:
            from management_common.instance.manifest import load
            holder = f"{load().name}:{socket.gethostname()}:{os.getpid()}"
        self.holder = holder
        self._indexed_model = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def context(self) -> ResidentContext:
        if self._context is None:
            self._context = resident_context()
        return self._context

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="resident-context-worker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 30.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            if self._thread.is_alive():
                return  # A running worker must not release its lease early.
            self._thread = None
        try:
            self.context.store.release_worker_lease(self.holder)
        except Exception:  # noqa: BLE001 - the lease expires by itself
            _LOG.warning("Resident context worker lease release failed; another holder waits for it to expire",
                         exc_info=True)

    def _run(self) -> None:
        holding = False
        last_lease = last_catalog = last_reconcile = 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            try:
                if not holding or now - last_lease >= LEASE_RENEW_SECONDS:
                    was_holding = holding
                    holding = self.context.store.hold_worker_lease(self.holder, ttl_seconds=LEASE_TTL_SECONDS)
                    last_lease = now
                    if holding and not was_holding:
                        self._take_over()
                        last_catalog = last_reconcile = 0.0
                if not holding:
                    self._stop.wait(LEASE_RENEW_SECONDS)
                    continue
                busy = self.run_once(
                    sync_catalog=now - last_catalog >= self.context.settings.catalog_sync_seconds,
                    reconcile=now - last_reconcile >= self.context.settings.reconcile_seconds,
                )
                if busy.get("catalog"):
                    last_catalog = now
                if busy.get("reconcile"):
                    last_reconcile = now
                self._stop.wait(2.0)
            except Exception:  # noqa: BLE001 - the worker keeps running; PostgreSQL may come back
                _LOG.warning("Resident discovery worker step failed", exc_info=True)
                self._stop.wait(10.0)

    def _take_over(self) -> None:
        store = self.context.store
        store.discard_inactive_jobs()
        self._indexed_model = None

    def run_once(self, *, sync_catalog: bool = False, reconcile: bool = False) -> dict[str, Any]:
        """Reconcile discovery inputs and admit changed work."""

        context = self.context
        ran: dict[str, Any] = {}
        if sync_catalog:
            try:
                context.sync_catalog(lease_holder=self.holder)
            except Exception:  # noqa: BLE001 - keep the last known catalog
                _LOG.warning("Resident discovery catalog sync failed", exc_info=True)
            ran["catalog"] = True
        if reconcile:
            context.reconcile()
            model = context.store.embedding_model()
            if model and model != self._indexed_model:
                context.store.enqueue_embedding_backfill()
            self._indexed_model = model
            ran["reconcile"] = True
        return ran


_WORKER: ResidentContextWorker | None = None


def start_worker() -> ResidentContextWorker:
    global _WORKER
    if _WORKER is None:
        _WORKER = ResidentContextWorker()
        _WORKER.start()
    return _WORKER


def stop_worker() -> None:
    global _WORKER
    if _WORKER is not None:
        _WORKER.stop()
        _WORKER = None
