"""Mechanical Resident discovery work inside SocietyService.

The elected SocietyService task scanner consumes catalog and conversation changes.
"""
from __future__ import annotations

import logging
import threading
import time

from management_common.portal.database import _database_schema
from management_common.state import changes
from management_common.state.notifications import generations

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
        database = self.context.store.database
        streams = {"resident-catalog": "", "lineage-catalog": "", "conversation": _database_schema("society")}
        clock = generations(database.dsn)
        deps = [changes.schema() + ":stream:" + name for name in streams]
        cursors = {}
        retries = {}
        while not self._stop.is_set():
            if not self.scanner.leader:
                cursors.clear()
                retries.clear()
                self._stop.wait(1)
                continue
            try:
                token = clock.snapshot(*deps)
                with database.read_current() as conn:
                    pages = {stream: changes.page(conn, stream, scope, after=cursors.get(stream))
                             for stream, scope in streams.items()}
                conversation = pages["conversation"]
                with scanner_scope(self.scanner.owner):
                    if any(p.reset or p.items for name, p in pages.items() if name != "conversation"):
                        self.context.sync_catalog()
                    residents = set(self.context.store.summary_candidates() if conversation.reset else
                                    [rid for rid, present, _ in conversation.items if present])
                    now = time.monotonic()
                    residents.update(rid for rid, due in retries.items() if due <= now)
                    for rid in sorted(residents):
                        if self._stop.is_set():
                            return
                        if not self.scanner.leader:
                            cursors.clear()
                            retries.clear()
                            break
                        try:
                            self.context.check_resident(rid)
                            retries.pop(rid, None)
                        except Exception:
                            _LOG.exception("Resident discovery check failed for %s", rid)
                            retries[rid] = time.monotonic() + 30
                    else:
                        cursors = {stream: page.cursor for stream, page in pages.items()}
                if not cursors:
                    continue
                if any(p.cursor < p.head for p in pages.values()):
                    continue
                if token is None:
                    self._stop.wait(3)
                else:
                    while (not self._stop.is_set() and self.scanner.leader and clock.current(token)
                           and not any(due <= time.monotonic() for due in retries.values())):
                        clock.wait(token, timeout=1)
            except Exception:
                _LOG.exception("Resident discovery could not consume changes")
                self._stop.wait(3)


_WORKER: ResidentContextWorker | None = None


def start_worker() -> ResidentContextWorker:
    global _WORKER
    if _WORKER is None:
        from management_common.tasks.runtime import local_scanner
        _WORKER = ResidentContextWorker(local_scanner("SocietyService"))
        _WORKER.start()
    return _WORKER


def stop_worker() -> None:
    global _WORKER
    if _WORKER is not None:
        _WORKER.stop()
        _WORKER = None
