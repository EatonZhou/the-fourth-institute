"""Mechanical Resident discovery work inside SocietyService.

The elected SocietyService task scanner owns catalog and reconciliation work.
"""
from __future__ import annotations

import logging
import threading
import time

from .store import scanner_scope
from .service import ResidentContext, resident_context

_LOG = logging.getLogger(__name__)


class ResidentContextWorker:
    def __init__(self, scanner, context: ResidentContext | None = None) -> None:
        self._context = context
        self.scanner = scanner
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
                return
            self._thread = None

    def _run(self) -> None:
        settings = self.context.settings
        routines = (
            (self.context.sync_catalog, settings.catalog_sync_seconds),
            (self.context.reconcile, settings.reconcile_seconds),
        )
        due = {}
        while not self._stop.is_set():
            if not self.scanner.leader:
                due.clear()
                self._stop.wait(settings.reconcile_seconds)
                continue
            for run, interval in routines:
                if self._stop.is_set():
                    return
                if time.monotonic() >= due.get(run, 0):
                    with scanner_scope(self.scanner.owner):
                        try:
                            run()
                        except Exception:
                            _LOG.warning("Resident discovery %s failed", run.__name__, exc_info=True)
                            interval = min(interval, settings.reconcile_seconds)
                    due[run] = time.monotonic() + interval
            self._stop.wait(max(0.0, min(due.values()) - time.monotonic()))


_WORKER: ResidentContextWorker | None = None


def start_worker() -> ResidentContextWorker:
    global _WORKER
    if _WORKER is None:
        from management_portal.resources.business_tasks_runtime import local_scanner
        _WORKER = ResidentContextWorker(local_scanner("SocietyService"))
        _WORKER.start()
    return _WORKER


def stop_worker() -> None:
    global _WORKER
    if _WORKER is not None:
        _WORKER.stop()
        _WORKER = None
