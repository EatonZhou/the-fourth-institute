"""The adapter layer: queues adapter refreshes, finds the sources that changed and
applies the adapters' scans to the store."""
from __future__ import annotations
from management_common.clock import utc_now_iso
from management_common.feature_contributions import contributions
from management_common.runtime_configuration import configuration

import json
import logging
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from management_common.scan_cancellation import ScanCancelled, cancellable_scan, check_scan_cancelled
from management_portal.resources import timing
from management_common.text_values import stripped_text, unique_texts
from management_portal.resources.registry_store import parse_registry_change_key
from management_portal.notifications.file_watch import RecursiveFileChangeWatcher

from management_portal.resources.resource_index_adapters import (
    ResourceAdapter, _adapter_projection_code_fingerprint, _known_paths,
    _routing_paths, _watch_directories,
)
from management_portal.resources.resource_index_records import ChangeSet
from management_portal.society_service.shared.resource_index_store import IndexStore


def resource_reconcile_seconds():
    return max(
        300,
        int(
            configuration().option('PORTAL_RESOURCE_INDEX_RECONCILE_SECONDS')
            or "300"
        ),
    )
LOGGER = logging.getLogger(__name__)
SLOW_REFRESH_SECONDS = 5.0
# A change is looked for from this long before the previous check started, so
# a file written just as that check began is not missed.
SOURCE_CHANGE_MARGIN_SECONDS = 2.0
SOURCE_CHANGE_TIMEOUT_SECONDS = 900.0
_SOURCE_CHANGE_FINDER = Path(__file__).resolve().parents[2] / "resources/resource_source_changes.py"


def _find_source_changes(request: dict[str, Any]) -> dict[str, Any]:
    """Run resource_source_changes.py on ``request`` in a child process."""
    check_scan_cancelled()
    command = [sys.executable, "-I", str(_SOURCE_CHANGE_FINDER)]
    # The request lists every indexed source (4,000 papers is about 300 KB),
    # more than a pipe holds. communicate() writes input only on its first
    # call, so a child that started reading after that call's 0.1 s never got
    # the rest and the scan hung until the timeout. A file needs no writer.
    with tempfile.TemporaryFile() as request_file:
        request_file.write(json.dumps(request, ensure_ascii=False).encode("utf-8"))
        request_file.seek(0)
        with subprocess.Popen(
            command, stdin=request_file, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ) as process:
            deadline = time.monotonic() + SOURCE_CHANGE_TIMEOUT_SECONDS
            try:
                while True:
                    check_scan_cancelled()
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command, SOURCE_CHANGE_TIMEOUT_SECONDS)
                    try:
                        stdout, stderr = process.communicate(timeout=min(0.1, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        continue
            except BaseException:
                process.kill()
                process.communicate()
                raise
    check_scan_cancelled()
    if process.returncode != 0:
        raise RuntimeError(
            "resource source change finder failed: "
            + stderr.decode("utf-8", errors="replace")[-1000:]
        )
    return json.loads(stdout)


@dataclass
class _RefreshCompletion:
    done: bool = False
    ok: bool = False


@dataclass
class _PendingRefresh:
    force: bool = False
    # A full refresh someone forced (overflow, the refresh API), as opposed to
    # a changed path that joined a pending check.
    rescan: bool = False
    periodic: bool = False
    full: bool = False
    rescan_types: set[str] = field(default_factory=set)
    paths: set[str] = field(default_factory=set)
    queued_at: float = 0.0
    completion: _RefreshCompletion = field(default_factory=_RefreshCompletion)


class AdapterLayer:
    """Apply explicit source changes to the persisted resource projection."""

    def __init__(
        self,
        store: IndexStore,
        adapters: Iterable[ResourceAdapter],
        *,
        start_worker: bool = True,
        on_projection_changed: Callable[[str, dict[str, Any]], None] | None = None,
        reconcile_seconds: float | None = None,
        merge_seconds: float = 0.1,
    ) -> None:
        self.store = store
        self.adapters = {adapter.name: adapter for adapter in adapters}
        self._on_projection_changed = on_projection_changed
        self._reconcile_seconds = max(0.05, float(resource_reconcile_seconds() if reconcile_seconds is None else reconcile_seconds))
        self._merge_seconds = max(0.0, float(merge_seconds))
        self._queue: queue.Queue[str] = queue.Queue()
        self._condition = threading.Condition(threading.RLock())
        self._pending: dict[str, _PendingRefresh] = {}
        self._latest_refresh: dict[str, _RefreshCompletion] = {}
        self._running: set[str] = set()
        self._stop_event = threading.Event()
        self._workers: list[threading.Thread] = []
        self._phase_times = threading.local()
        self._publish_lock = threading.RLock()
        self._deferred: set[str] = set()
        self._next_reconcile = time.monotonic() + self._reconcile_seconds
        self._watched_adapters: set[str] = set()
        self._file_detector: RecursiveFileChangeWatcher | None = None
        # Real paths of each adapter's sources from its last change check;
        # a changed-file update reuses them instead of resolving every record.
        self._source_resolutions: dict[str, dict[str, Path]] = {}
        self._content_files = None
        if start_worker:
            if configuration().watch_filesystem:
                indexed_types = {kind for adapter in self.adapters.values() for kind in adapter.resource_types}
                providers = {kind: discover for kind, discover in contributions("resource.content_roots")
                             if kind in indexed_types}
                if providers:
                    from management_portal.notifications.content_files import RegisteredFileEvents

                    def discover_roots(types):
                        for kind in types:
                            yield from providers[kind]()

                    self._content_files = RegisteredFileEvents(set(providers), discover_roots)
                self._file_detector = RecursiveFileChangeWatcher(
                    self._watch_roots,
                    self._handle_file_change,
                    self._handle_file_overflow,
                    thread_name="portal-resource-index-files",
                    watch_limit=4096,
                    recursive=False,
                    track_new_directories=True,
                )
                self._file_detector.start()
            self.request_refresh(self.adapters)
            for index in range(min(4, len(self.adapters))):
                worker = threading.Thread(target=self._run, name=f"portal-resource-index-{index}", daemon=True)
                self._workers.append(worker)
                worker.start()

    def _handle_file_change(self, path: str) -> None:
        if not self._stop_event.is_set():
            self.notify_change(path=path)

    def _handle_file_overflow(self) -> None:
        with self._condition:
            if self._watched_adapters and not self._stop_event.is_set():
                self.request_refresh(sorted(self._watched_adapters), force=True)

    def _completed_refresh(
        self,
        adapter: str,
        result: dict[str, Any],
        *,
        forced: bool,
    ) -> dict[str, Any]:
        if self._stop_event.is_set():
            return result
        if self._content_files and self.adapters[adapter].resource_types & self._content_files.types:
            if forced or result.get("changed"):
                self._content_files.refresh.set()
        callback = self._on_projection_changed
        if callback is not None and (forced or bool(result.get("changed"))):
            try:
                callback(adapter, dict(result))
            except Exception:
                LOGGER.exception(
                    "resource projection committed but notification failed: %s",
                    adapter,
                )
        return result

    def _watch_roots(self) -> list[Path]:
        # Paper manifests and reviews share one account-independent tree.
        roots = {}
        for name, adapter in self.adapters.items():
            discover = getattr(adapter, "watch_directories", None)
            if callable(discover):
                if discover not in roots:
                    roots[discover] = tuple(discover())
                if roots[discover]:
                    with self._condition:
                        self._watched_adapters.add(name)
        return _watch_directories(path for paths in roots.values() for path in paths)

    def _sync_file_watches(self, adapter: ResourceAdapter) -> None:
        discover = getattr(adapter, "watch_directories", None)
        if self._file_detector is None or not callable(discover):
            return
        started = time.monotonic()
        try:
            directories = tuple(discover())
            if directories:
                with self._condition:
                    self._watched_adapters.add(adapter.name)
                self._file_detector.add_directories(directories)
        finally:
            self._phase_times.discovery = time.monotonic() - started

    @contextmanager
    def _publishing(self):
        started = time.monotonic()
        with self._publish_lock:
            acquired = time.monotonic()
            phases = self._phase_times
            phases.lock_wait = getattr(phases, "lock_wait", 0.0) + (acquired - started)
            try:
                yield
            finally:
                phases.commit = getattr(phases, "commit", 0.0) + (time.monotonic() - acquired)

    def stop(self, *, timeout: float = 180.0) -> None:
        with self._condition:
            self._stop_event.set()
            self._pending.clear()
            self._condition.notify_all()
        for _ in self._workers:
            self._queue.put("")
        if self._content_files:
            self._content_files.stop()
        if self._file_detector is not None:
            self._file_detector.stop()
        deadline = time.monotonic() + timeout
        for worker in self._workers:
            worker.join(timeout=max(0, deadline - time.monotonic()))
            if worker.is_alive():
                raise RuntimeError("resource index worker did not stop before store flush")
        with self._condition:
            if not self._condition.wait_for(lambda: not self._running, timeout=max(0, deadline - time.monotonic())):
                raise RuntimeError("resource index refresh did not stop before store flush")
        self.store.flush()

    def request_refresh(
        self,
        adapters: Iterable[str] = (),
        *,
        force: bool = False,
        paths: Iterable[str] = (),
        resource_type: str = "",
    ) -> list[str]:
        names = list(adapters) or list(self.adapters)
        unknown = sorted(set(names) - set(self.adapters))
        if unknown:
            raise ValueError(f"unknown resource index adapter: {', '.join(unknown)}")
        clean_paths = {stripped_text(path) for path in paths if stripped_text(path)}
        queued: list[str] = []
        with self._condition:
            if self._stop_event.is_set():
                return []
            for name in names:
                scoped = set()
                if resource_type and callable(getattr(self.adapters[name], "type_fingerprints", None)):
                    scoped.add(resource_type)
                rescan = bool(force) and not clean_paths and not scoped
                previous = self._pending.get(name)
                if previous is None:
                    self._pending[name] = _PendingRefresh(
                        force=bool(force),
                        rescan=rescan,
                        rescan_types=scoped,
                        full=not clean_paths,
                        paths=set(clean_paths),
                        queued_at=time.monotonic(),
                    )
                    self._latest_refresh[name] = self._pending[name].completion
                    self._queue.put(name)
                    queued.append(name)
                else:
                    previous.force = previous.force or bool(force)
                    previous.rescan = previous.rescan or rescan
                    previous.full = previous.full or not clean_paths
                    previous.paths.update(clean_paths)
                    previous.rescan_types.update(scoped)
            self._condition.notify_all()
        return queued

    def matching_adapters(self, *, path: str = "", adapters: Iterable[str] = ()) -> list[str]:
        names = [stripped_text(value) for value in adapters if stripped_text(value)]
        registry_change = parse_registry_change_key(path)
        if registry_change is not None:
            names.extend(
                name for name, adapter in self.adapters.items()
                if registry_change[0] in getattr(adapter, "registry_collections", ())
            )
        elif path:
            resolved = Path(path).expanduser().resolve(strict=False)
            token = _routing_paths.set({str(path): resolved, str(resolved): resolved})
            try:
                names.extend(
                    name for name, adapter in self.adapters.items() if adapter.owns_path(resolved)
                )
            finally:
                _routing_paths.reset(token)
        return unique_texts(names)

    def notify_change(self, *, path: str = "", adapters: Iterable[str] = ()) -> list[str]:
        matched = self.matching_adapters(path=path, adapters=adapters)
        return self.request_refresh(
            matched,
            force=True,
            paths=[path] if path else [],
        ) if matched else []

    def project_registered(
        self, resource_type: str, record: dict[str, Any],
    ) -> dict[str, Any]:
        """Publish one committed registration without waiting for the scan queue."""
        return self._project_one(resource_type, record, refresh_source=False)

    def project_updated(self, resource_type: str, record: dict[str, Any]) -> dict[str, Any]:
        """Read and persist the changed object's current summary, not an adapter scan."""
        return self._project_one(resource_type, record, refresh_source=True)

    def project_relocated(self, records: Iterable[dict[str, Any]]) -> dict[str, Any]:
        """Publish a committed relocation batch through the live index owner.

        The caller holds these scopes across its domain commit and this call.
        Read the new authoritative paths, never the previous index locations.
        A single direct ChangeSet also fences scans started before the move.
        """
        from contextlib import ExitStack
        from management_portal.resources.locking import mutation_projection_scope

        records = list(records)
        ids = [stripped_text(record.get("resource_id")) for record in records]
        if not ids or any(not rid for rid in ids) or len(set(ids)) != len(ids):
            raise ValueError("relocation projection requires distinct resource IDs")
        with ExitStack() as locks:
            for rid in sorted(ids):
                locks.enter_context(mutation_projection_scope(rid))
            groups = {}
            for record in records:
                owners = [adapter for adapter in self.adapters.values()
                          if record.get("resource_type") in adapter.resource_types
                          and callable(getattr(adapter, "project_records", None))]
                if len(owners) != 1:
                    raise ValueError("relocation resource requires one batch projection owner")
                groups.setdefault(owners[0].name, []).append(record)
            changes = []
            for name, items in groups.items():
                summaries = self.adapters[name].project_records(items)
                if (len(summaries) != len(items)
                        or {s.get("resource_id") for s in summaries} != {r['resource_id'] for r in items}):
                    raise ValueError("relocation projection changed resource identities")
                changes.append(ChangeSet(name, upserts=tuple(summaries),
                    source_state=self.store.adapter_source_state(name)))
            with self._publish_lock:
                result = self.store.apply_batch(changes, direct=True)
                if set(result["upserted_ids"]) != set(ids):
                    raise RuntimeError("relocation projection rejected committed resources")
                for applied in result['results']:
                    self._completed_refresh(applied['adapter'], {
                        **applied, "changed": True, "scanned": False, "incremental": True,
                    }, forced=True)
                return result

    def _project_one(self, resource_type, record, *, refresh_source):
        from management_portal.resources.locking import mutation_projection_scope
        with mutation_projection_scope(record["resource_id"]):
            return self._project_one_locked(resource_type, record, refresh_source=refresh_source)

    def _project_one_locked(self, resource_type, record, *, refresh_source):
        resource_id = stripped_text(record.get("resource_id"))
        try:
            previous = self.store.internal_get(resource_id)
        except KeyError:
            previous = None
        owners = [adapter for adapter in self.adapters.values()
                  if resource_type in adapter.resource_types]
        owner_name = stripped_text(((previous or record).get("source") or {}).get("adapter"))
        if owner_name:
            owners = [adapter for adapter in owners if adapter.name == owner_name]
        if len(owners) > 1 and record.get("path"):
            owners = [adapter for adapter in owners if adapter.owns_path(Path(record["path"]))]
        if len(owners) != 1:
            raise ValueError(f"registration has no unique index adapter: {resource_type}")
        adapter = owners[0]
        projector = getattr(adapter, "project_record", None)
        scan_changes = getattr(adapter, "scan_changes", None)
        change_key = getattr(adapter, "change_key", None)
        path = (change_key(resource_type, resource_id) if refresh_source and callable(change_key)
                else stripped_text(record.get("path")))
        if refresh_source and previous and not callable(change_key):
            # A companion-file edit also changes the primary's version. Read
            # the root's existing source, never index the companion as a root.
            path = stripped_text((previous.get("source") or {}).get("path")) or path
        if callable(projector) and not (refresh_source and path and callable(scan_changes)):
            summary = projector(resource_type, record)
        else:
            if not path or not callable(scan_changes):
                raise ValueError(f"adapter {adapter.name} cannot project one registration")
            changes = scan_changes(
                (path,), [previous] if previous else [],
                self.store.adapter_source_state(adapter.name),
            )
            if changes is None:
                raise RuntimeError(f"adapter {adapter.name} cannot project one changed resource")
            matches = [item for item in changes.upserts
                       if stripped_text(item.get("resource_id")) == resource_id]
            if len(matches) != 1:
                raise RuntimeError(f"adapter {adapter.name} did not find registered {resource_id}")
            summary = matches[0]
        if stripped_text(summary.get("resource_id")) != resource_id:
            raise ValueError("registration projection changed resource identity")
        with self._publish_lock:
            result = self.store.apply(
                ChangeSet(adapter.name, upserts=(summary,),
                          source_state=self.store.adapter_source_state(adapter.name)),
                direct=True,
            )
            if resource_id not in result["upserted_ids"]:
                raise RuntimeError(f"registration projection rejected {resource_id}")
            self._completed_refresh(adapter.name, {
                **result, "changed": True, "scanned": False, "incremental": True,
            }, forced=True)
            return result

    def project_unregistered(
        self, resource_type: str, resource_id: str, *, guard: AbstractContextManager[bool] | None = None,
    ) -> dict[str, Any]:
        from management_portal.resources.locking import mutation_projection_scope
        # Wait for the publisher before opening the deletion guard's database
        # transaction. The current publisher may need that same registry pool.
        with mutation_projection_scope(resource_id), self._publish_lock:
            with (guard if guard is not None else nullcontext(True)) as current:
                if not current:
                    return {}
                return self._project_unregistered_locked(resource_type, resource_id)

    def _project_unregistered_locked(self, resource_type: str, resource_id: str) -> dict[str, Any]:
        """Remove a committed identity before callers query the derived list.

        The direct revision also fences scans begun before the unregistration,
        including a scan whose first observation of this ID is still in flight.
        """
        owners = [adapter for adapter in self.adapters.values()
                  if resource_type in adapter.resource_types]
        if not owners:
            raise ValueError(f"unregistration has no index adapter: {resource_type}")
        try:
            record = self.store.internal_get(resource_id)
        except KeyError:
            record = None
        if record is not None:
            owner = record["source"]["adapter"]
            if record["resource_type"] != resource_type or owner not in {a.name for a in owners}:
                raise ValueError(f"unregistration index ownership mismatch: {resource_id}")
            # A type may have several sources (Knowledge and Paper reviews).
            # Delete through the recorded owner before fencing the other sources;
            # adapters must never delete a record belonging to another adapter.
            owners.sort(key=lambda adapter: adapter.name != owner)
        results = []
        for adapter in owners:
            result = self.store.apply(ChangeSet(
                adapter.name, deletes=(resource_id,),
                source_state=self.store.adapter_source_state(adapter.name),
            ), direct=True)
            self._completed_refresh(adapter.name, {
                **result, "changed": True, "scanned": False, "incremental": True,
            }, forced=True)
            results.append(result)
        return {
            **results[0],
            "adapters": [adapter.name for adapter in owners],
            "deleted": sum(result["deleted"] for result in results),
            "deleted_ids": sorted({rid for result in results for rid in result["deleted_ids"]}),
        }

    def refresh_now(
        self,
        adapter_name: str,
        *,
        force: bool = False,
        paths: Iterable[str] = (),
        rescan: bool | None = None,
        joined_paths: Iterable[str] = (),
        rescan_types: Iterable[str] = (),
        _claimed: bool = False,
    ) -> dict[str, Any]:
        """Refresh one adapter.

        ``paths`` asks for an incremental update of those sources.  Without
        them the adapter is checked as a whole.  An adapter that tracks its
        source changes re-reads only the changed sources, unless ``rescan``
        (by default ``force``) asks for a full scan; ``joined_paths`` are
        changed paths that arrived while the check waited.  Other adapters
        scan when ``force`` is set or their fingerprint changed.
        """
        adapter = self.adapters.get(adapter_name)
        if adapter is None:
            raise ValueError(f"unknown resource index adapter: {adapter_name}")
        if not _claimed:
            direct_completion = self._claim_direct_refresh(adapter_name)
        succeeded = True
        started = time.perf_counter()
        try:
            check_scan_cancelled()
            scan_started_generation = self.store.generation()
            joined = tuple(sorted({stripped_text(path) for path in joined_paths if stripped_text(path)}))
            clean_paths = tuple(sorted({stripped_text(path) for path in paths if stripped_text(path)}))
            rescan = (force and not clean_paths) if rescan is None else bool(rescan)
            incremental_scan = getattr(adapter, "scan_changes", None)
            previous_state = self.store.adapter_source_state(adapter_name)
            saved_version = previous_state.get("projection_code_fingerprint", "")
            typed = callable(getattr(adapter, "type_fingerprints", None))
            if clean_paths and self.store.adapter_has_snapshot(adapter_name):
                if typed:
                    rescan = rescan or not isinstance(previous_state.get("type_fingerprints"), dict)
                else:
                    rescan = rescan or saved_version != _adapter_projection_code_fingerprint(adapter)
            if clean_paths and not rescan and callable(incremental_scan):
                applied = self._refresh_paths(
                    adapter_name,
                    incremental_scan,
                    clean_paths,
                    started=started,
                    force=force,
                    scan_started_generation=scan_started_generation,
                )
                if applied is not None:
                    return applied
                # The adapter cannot apply these paths alone.
                incremental_failed = True
            else:
                incremental_failed = False
            source_scope = getattr(adapter, "source_scope", None)
            tracks_changes = callable(source_scope) and callable(incremental_scan)
            check_started = time.time()
            if typed:
                return self._refresh_types(
                    adapter, previous_state, started=started, force=force,
                    rescan=rescan or incremental_failed, joined_paths=joined,
                    rescan_types=rescan_types,
                    scan_started_generation=scan_started_generation,
                )
            if tracks_changes:
                if (
                    not rescan
                    and not incremental_failed
                    and self.store.adapter_has_snapshot(adapter_name)
                ):
                    checked = self._refresh_changed_sources(
                        adapter_name,
                        adapter,
                        previous_state,
                        check_started,
                        joined,
                        started=started,
                        force=force,
                        scan_started_generation=scan_started_generation,
                    )
                    if checked is not None:
                        return checked
                scan_state = self._source_tracking_state(adapter, source_scope(), check_started)
            else:
                fingerprint = adapter.fingerprint()
                check_scan_cancelled()
                if (
                    not force
                    and self.store.adapter_has_snapshot(adapter_name)
                    and saved_version == _adapter_projection_code_fingerprint(adapter)
                    and stripped_text(previous_state.get("fingerprint")) == fingerprint
                ):
                    with self._publishing():
                        check_scan_cancelled()
                        self.store.mark_checked(
                            adapter_name,
                            {
                                **previous_state,
                                "fingerprint": fingerprint,
                                "projection_code_fingerprint": _adapter_projection_code_fingerprint(adapter),
                                "checked_at": utc_now_iso(),
                            },
                        )
                        return self._unchanged_refresh(adapter_name, started, force=force)
                scan_state = {"fingerprint": fingerprint}
            return self._scan_and_publish(
                adapter_name,
                adapter,
                previous_state,
                scan_state,
                started=started,
                force=force,
                scan_started_generation=scan_started_generation,
            )
        except Exception as exc:
            succeeded = False
            with self._publishing():
                self.store.mark_error(
                    adapter_name,
                    exc,
                )
            raise
        finally:
            if not _claimed:
                self._release_direct_refresh(adapter_name, direct_completion, succeeded)

    def _refresh_types(
        self, adapter, previous, *, started, force, rescan, joined_paths, rescan_types,
        scan_started_generation,
    ):
        """Reconcile independent projections sharing one registry adapter."""
        current = adapter.type_fingerprints()
        saved = previous.get("type_fingerprints")
        has_snapshot = self.store.adapter_has_snapshot(adapter.name)
        scoped = has_snapshot and isinstance(saved, dict) and not rescan
        changed = None
        state = {"type_fingerprints": current,
                 "projection_code_fingerprint": _adapter_projection_code_fingerprint(adapter)}
        if scoped:
            changed = {kind for kind in current.keys() | saved.keys()
                       if current.get(kind) != saved.get(kind)}
            changed.update(rescan_types)
            # A path can carry an owner change even before its watermark advances.
            # Apply joined notifications using the normal per-ID delta contract.
            delta = None
            if joined_paths:
                delta = self._refresh_paths(
                    adapter.name, adapter.scan_changes, joined_paths, started=started,
                    force=force, scan_started_generation=scan_started_generation,
                )
                if delta is None:
                    changed.update(current)
                previous = self.store.adapter_source_state(adapter.name)
            if not changed:
                with self._publishing():
                    check_scan_cancelled()
                    self.store.mark_checked(adapter.name, {**previous, **state, "checked_at": utc_now_iso()})
                    if delta is not None:
                        return delta
                    return self._unchanged_refresh(adapter.name, started, force=force)
        return self._scan_and_publish(
            adapter.name, adapter, previous, state, started=started, force=force,
            scan_started_generation=scan_started_generation, resource_types=changed,
        )

    def _claim_direct_refresh(self, adapter_name: str) -> _RefreshCompletion:
        """Mark a refresh called outside the queue as running; its completion answers waiters."""
        with self._condition:
            if self._stop_event.is_set():
                raise RuntimeError("resource index refresh stopped")
            if adapter_name in self._running:
                raise RuntimeError(f"adapter refresh already running: {adapter_name}")
            self._running.add(adapter_name)
            direct_completion = _RefreshCompletion()
            if adapter_name not in self._pending:
                self._latest_refresh[adapter_name] = direct_completion
        return direct_completion

    def _release_running(self, name: str) -> None:
        # A worker may have taken the single follow-up ticket during this scan.
        self._running.remove(name)
        if name in self._deferred:
            self._deferred.remove(name)
            if not self._stop_event.is_set():
                self._queue.put(name)
        self._condition.notify_all()

    def _release_direct_refresh(
        self, adapter_name: str, direct_completion: _RefreshCompletion, succeeded: bool,
    ) -> None:
        with self._condition:
            direct_completion.ok = succeeded
            direct_completion.done = True
            self._release_running(adapter_name)

    def _refresh_paths(
        self,
        adapter_name: str,
        incremental_scan: Callable[..., ChangeSet | None],
        paths: tuple[str, ...],
        *,
        started: float,
        force: bool,
        scan_started_generation: int,
    ) -> dict[str, Any] | None:
        """Apply the changes of ``paths`` alone, or None when the adapter cannot."""
        previous_records = self.store.adapter_records_snapshot(adapter_name)
        previous_state = self.store.adapter_source_state(adapter_name)
        token = _known_paths.set(self._source_resolutions.get(adapter_name))
        try:
            changes = self._scan_paths(
                adapter_name,
                incremental_scan,
                paths,
                previous_records,
                previous_state,
            )
        finally:
            _known_paths.reset(token)
        if changes is None:
            return None
        return self._apply_incremental(
            adapter_name,
            changes,
            paths,
            previous_records,
            previous_state,
            {"incremental_checked_at": utc_now_iso()},
            started=started,
            force=force,
            scan_started_generation=scan_started_generation,
        )

    def _scan_and_publish(
        self,
        adapter_name: str,
        adapter: ResourceAdapter,
        previous_state: dict[str, Any],
        scan_state: dict[str, Any],
        *,
        started: float,
        force: bool,
        scan_started_generation: int,
        resource_types: set[str] | None = None,
    ) -> dict[str, Any]:
        """Replace a whole snapshot or just the selected resource types."""
        check_scan_cancelled()
        if resource_types is None:
            records, source_state = adapter.scan()
        else:
            records, partial = adapter.scan_types(resource_types & set(adapter.resource_types))
            source_state = dict(previous_state)
            for kind in resource_types:
                source_state.pop(kind + "_count", None)
            prior_errors = [
                item for item in previous_state.get("resource_errors", ())
                if (item.get("resource_type") or str(item.get("resource_id", "")).partition("_")[0])
                not in resource_types
            ]
            source_state.update(partial)
            if "counts" in partial:
                counts = {k: v for k, v in previous_state.get("counts", {}).items()
                          if k not in resource_types}
                source_state["counts"] = {**counts, **partial["counts"]}
            source_state["resource_errors"] = [*prior_errors, *partial.get("resource_errors", ())]

        check_scan_cancelled()
        projection_changed = bool(source_state.get("projection_signature")) and (
            stripped_text(source_state.get("projection_signature"))
            != stripped_text(previous_state.get("projection_signature"))
        )
        recover = getattr(adapter, "recover_snapshot", None)
        if resource_types is None and callable(recover):
            records, source_state = recover(
                self.store.records_for_adapter(adapter_name),
                records,
                source_state,
            )
        check_scan_cancelled()
        self._sync_file_watches(adapter)
        with self._publishing():
            check_scan_cancelled()
            published = self.store.publish_snapshot(
                adapter_name,
                records,
                {
                    **source_state,
                    **scan_state,
                    "projection_code_fingerprint": _adapter_projection_code_fingerprint(adapter),
                    "checked_at": utc_now_iso(),
                },
                scan_started_generation=scan_started_generation,
                **({"resource_types": resource_types} if resource_types is not None else {}),
            )
            return self._completed_refresh(adapter_name, {
                **published,
                "changed": bool(
                    published.get("upserted")
                    or published.get("deleted")
                    or projection_changed
                ),
                "scanned": True,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            }, forced=force)

    def _unchanged_refresh(
        self,
        adapter_name: str,
        started: float,
        *,
        force: bool,
    ) -> dict[str, Any]:
        return self._completed_refresh(adapter_name, {
            "adapter": adapter_name,
            "changed": False,
            "resource_count": int(
                (self.store.status().get("adapters", {}).get(adapter_name) or {}).get("resource_count") or 0
            ),
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
        }, forced=force)

    def _scan_paths(
        self,
        adapter_name: str,
        incremental_scan: Callable[..., ChangeSet | None],
        paths: tuple[str, ...],
        previous_records: Sequence[dict[str, Any]],
        previous_state: dict[str, Any],
    ) -> ChangeSet | None:
        try:
            return incremental_scan(paths, previous_records, previous_state)
        except Exception:
            # Each path is retried alone and a path that fails again becomes a
            # resource error; this says why the paths together failed.
            LOGGER.warning(
                "resource index %s: incremental scan of %d paths failed; retrying them one by one",
                adapter_name, len(paths), exc_info=True,
            )
            return self._retry_incremental_paths(
                adapter_name,
                incremental_scan,
                paths,
                previous_records,
                previous_state,
            )

    def _apply_incremental(
        self,
        adapter_name: str,
        changes: ChangeSet,
        paths: tuple[str, ...],
        previous_records: Sequence[dict[str, Any]],
        previous_state: dict[str, Any],
        state: dict[str, Any],
        *,
        started: float,
        force: bool,
        scan_started_generation: int | None = None,
    ) -> dict[str, Any]:
        if not isinstance(changes, ChangeSet) or changes.adapter != adapter_name:
            raise ValueError(f"adapter {adapter_name} returned an invalid incremental ChangeSet")
        wanted = {stripped_text(record.get('resource_id')) for record in changes.upserts} | set(changes.deletes)
        previous_by_id = (previous_records.records_by_id(wanted)
                          if hasattr(previous_records, 'records_by_id') else
                          {record['resource_id']: record for record in previous_records})
        changed_upserts = tuple(
            record
            for record in changes.upserts
            if previous_by_id.get(stripped_text(record.get("resource_id"))) != record
        )
        changed_deletes = tuple(
            resource_id
            for resource_id in changes.deletes
            if resource_id in previous_by_id
        )
        incremental_errors = self._incremental_resource_errors(
            previous_state,
            changes.source_state,
            paths,
        )
        check_scan_cancelled()
        with self._publishing():
            check_scan_cancelled()
            published = self.store.apply(
                ChangeSet(
                    adapter=adapter_name,
                    upserts=changed_upserts,
                    deletes=changed_deletes,
                    source_state={
                        **previous_state,
                        **changes.source_state,
                        "resource_errors": incremental_errors,
                        **state,
                    },
                ),
                scan_started_generation=scan_started_generation,
            )
            return self._completed_refresh(adapter_name, {
                **published,
                "changed": bool(changed_upserts or changed_deletes),
                "scanned": True,
                "incremental": True,
                "path_count": len(paths),
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            }, forced=force)

    @staticmethod
    def _source_tracking_state(
        adapter: ResourceAdapter,
        scope: dict[str, Any],
        check_started: float,
    ) -> dict[str, Any]:
        """What a change check compares against next time, taken before scanning."""
        return {
            "sources_since": check_started,
            "projection_code_fingerprint": _adapter_projection_code_fingerprint(adapter),
            "registry_fingerprint": (
                adapter._registry_fingerprint()
                if getattr(adapter, "registry_collections", ())
                else ""
            ),
            "present_files": sorted(
                path for path in scope.get("files") or ()
                if os.path.exists(path)
            ),
        }

    def _refresh_changed_sources(
        self,
        adapter_name: str,
        adapter: ResourceAdapter,
        previous_state: dict[str, Any],
        check_started: float,
        joined_paths: tuple[str, ...],
        *,
        started: float,
        force: bool,
        scan_started_generation: int,
    ) -> dict[str, Any] | None:
        """Apply only the sources changed since the previous check.

        Returns None when the adapter has to be scanned as a whole: it was
        never checked this way, the index code or the registries it reads
        changed, or the adapter cannot apply the changed paths alone.
        """
        since = previous_state.get("sources_since")
        scope = adapter.source_scope()
        tracking = self._source_tracking_state(adapter, scope, check_started)
        if (
            not isinstance(since, (int, float))
            or previous_state.get("projection_code_fingerprint") != tracking["projection_code_fingerprint"]
            or stripped_text(previous_state.get("registry_fingerprint")) != tracking["registry_fingerprint"]
        ):
            return None
        previous_records = self.store.adapter_records_snapshot(adapter_name)
        sources = previous_records.source_paths()
        resolution_paths = set(sources)
        extra_paths = getattr(adapter, "source_resolution_paths", None)
        if callable(extra_paths):
            # The adapter owns which fields locate its sources. Older/full
            # history hooks retain their complete detached sequence contract.
            fields = getattr(adapter, 'source_resolution_fields', None)
            resolution_records = (previous_records.projected_records(fields)
                                  if fields is not None else previous_records)
            resolution_paths.update(extra_paths(resolution_records))
        found = _find_source_changes({
            **scope,
            "since": float(since) - SOURCE_CHANGE_MARGIN_SECONDS,
            "paths": sorted(resolution_paths),
        })
        known = {raw: Path(real) for raw, real in (found.get("resolved") or {}).items()}
        self._source_resolutions[adapter_name] = known
        vanished = set(previous_state.get("present_files") or ()) - set(tracking["present_files"])
        extra_changes = ()
        reconcile = getattr(adapter, "reconcile_source_changes", None)
        if callable(reconcile):
            extra_changes, checkpoint = reconcile(previous_state)
            tracking.update(checkpoint)
        changed_paths = tuple(sorted(
            set(extra_changes)
            | set(found.get("changed") or ())
            | (set(found.get("missing") or ()) & sources)
            | vanished
            | set(joined_paths)
        ))
        state = {**tracking, "checked_at": utc_now_iso()}
        if not changed_paths:
            with self._publishing():
                check_scan_cancelled()
                self.store.mark_checked(
                    adapter_name,
                    {**previous_state, **state},
                )
                return self._unchanged_refresh(adapter_name, started, force=force)
        token = _known_paths.set(known)
        try:
            changes = self._scan_paths(
                adapter_name,
                adapter.scan_changes,
                changed_paths,
                previous_records,
                previous_state,
            )
            if changes is None:
                return None
            return self._apply_incremental(
                adapter_name,
                changes,
                changed_paths,
                previous_records,
                previous_state,
                state,
                started=started,
                force=force,
                scan_started_generation=scan_started_generation,
            )
        finally:
            _known_paths.reset(token)

    @staticmethod
    def _incremental_resource_errors(
        previous_state: dict[str, Any],
        current_state: dict[str, Any],
        changed_paths: tuple[str, ...],
    ) -> list[dict[str, Any]]:
        changed = [
            Path(path).expanduser().resolve(strict=False)
            for path in changed_paths
        ]

        def affected(error: dict[str, Any]) -> bool:
            raw_path = stripped_text(error.get("path"))
            if not raw_path:
                return False
            path = Path(raw_path).expanduser().resolve(strict=False)
            return any(
                path == candidate
                or path in candidate.parents
                or candidate in path.parents
                for candidate in changed
            )

        errors = [
            dict(item)
            for item in previous_state.get("resource_errors") or []
            if isinstance(item, dict) and not affected(item)
        ]
        errors.extend(
            dict(item)
            for item in current_state.get("resource_errors") or []
            if isinstance(item, dict)
        )
        deduplicated: list[dict[str, Any]] = []
        seen: set[str] = set()
        for error in errors:
            key = json.dumps(error, ensure_ascii=False, sort_keys=True)
            if key in seen:
                continue
            seen.add(key)
            deduplicated.append(error)
        return deduplicated

    @staticmethod
    def _retry_incremental_paths(
        adapter_name: str,
        incremental_scan: Callable[..., ChangeSet | None],
        paths: tuple[str, ...],
        previous_records: Sequence[dict[str, Any]],
        previous_state: dict[str, Any],
    ) -> ChangeSet | None:
        previous_by_path = {
            stripped_text((record.get("source") or {}).get("path")): stripped_text(
                record.get("resource_id")
            )
            for record in previous_records
            if stripped_text((record.get("source") or {}).get("path"))
        }
        upserts: dict[str, dict[str, Any]] = {}
        deletes: set[str] = set()
        source_state: dict[str, Any] = {}
        resource_errors: list[dict[str, str]] = []
        for path in paths:
            try:
                changes = incremental_scan(
                    (path,),
                    previous_records,
                    previous_state,
                )
            except Exception as exc:
                resource_errors.append(
                    {
                        "resource_id": previous_by_path.get(path, ""),
                        "path": path,
                        "error": str(exc)[:1000],
                    }
                )
                continue
            if changes is None:
                return None
            if not isinstance(changes, ChangeSet) or changes.adapter != adapter_name:
                raise ValueError(
                    f"adapter {adapter_name} returned an invalid incremental ChangeSet"
                )
            resource_errors.extend(
                dict(item)
                for item in changes.source_state.get("resource_errors") or []
                if isinstance(item, dict)
            )
            source_state.update(
                {
                    key: value
                    for key, value in changes.source_state.items()
                    if key != "resource_errors"
                }
            )
            for resource_id in changes.deletes:
                clean_id = stripped_text(resource_id)
                if clean_id:
                    deletes.add(clean_id)
                    upserts.pop(clean_id, None)
            for record in changes.upserts:
                resource_id = stripped_text(record.get("resource_id"))
                if resource_id:
                    upserts[resource_id] = record
                    deletes.discard(resource_id)
        return ChangeSet(
            adapter=adapter_name,
            upserts=tuple(upserts[key] for key in sorted(upserts)),
            deletes=tuple(sorted(deletes)),
            source_state={
                **source_state,
                "last_incremental_path_count": len(paths),
                "resource_errors": resource_errors,
            },
        )

    def _run(self) -> None:
        while not self._stop_event.is_set():
            with self._condition:
                now = time.monotonic()
                if now >= self._next_reconcile:
                    self._next_reconcile = now + self._reconcile_seconds
                    idle = [name for name in self.adapters if name not in self._pending and name not in self._running]
                    if idle:
                        self.request_refresh(idle)
                        if "paper" in idle:
                            self._pending["paper"].periodic = True
                timeout = self._next_reconcile - now
            try:
                name = self._queue.get(timeout=timeout)
            except queue.Empty:
                continue
            if not name and self._stop_event.is_set():
                self._queue.task_done()
                break
            with self._condition:
                # A fixed window from the first change merges filesystem and
                # explicit notifications without starvation under steady writes.
                while not self._stop_event.is_set() and name not in self._running:
                    remaining = self._pending[name].queued_at + self._merge_seconds - time.monotonic()
                    if remaining <= 0:
                        break
                    self._condition.wait(remaining)
                if self._stop_event.is_set():
                    self._queue.task_done()
                    break
                if name in self._running:
                    self._deferred.add(name)
                    self._queue.task_done()
                    continue
                pending = self._pending.pop(name)
                self._running.add(name)
            started = time.monotonic()
            phases = self._phase_times
            phases.discovery = phases.lock_wait = phases.commit = 0.0
            ok = False
            result = None
            try:
                with cancellable_scan(self._stop_event):
                    result = self.refresh_now(
                        name,
                        force=pending.force,
                        rescan=pending.rescan,
                        paths=() if pending.full else pending.paths,
                        joined_paths=pending.paths if pending.full else (),
                        rescan_types=pending.rescan_types,
                        _claimed=True,
                    )
                    status = self.store.status().get("adapters", {}).get(name) or {}
                    ok = result is not None and not stripped_text(status.get("last_error"))
            except ScanCancelled:
                pass
            except Exception:
                # refresh_now already recorded the error in the adapter status.
                LOGGER.exception("resource index refresh failed: %s", name)
            finally:
                waited = started - pending.queued_at if pending.queued_at else 0.0
                ran = time.monotonic() - started
                if pending.periodic:
                    sample = {
                        "ran": round(ran, 4), "waited": round(waited, 4), "ok": ok,
                        "scanned": bool(result and result.get("scanned")),
                        "incremental": bool(result and result.get("incremental")),
                        "joined_paths": len(pending.paths), "forced": pending.force,
                    }
                    print("paper index periodic refresh: " + json.dumps(sample), file=sys.stderr, flush=True)
                timing.report_slow(
                    "resource index refresh",
                    max(waited, ran),
                    threshold=SLOW_REFRESH_SECONDS,
                    adapter=name,
                    waited=round(waited, 3),
                    ran=round(ran, 3),
                    scan=round(max(0., ran - phases.discovery - phases.lock_wait - phases.commit), 3),
                    directory_discovery=round(phases.discovery, 3),
                    publish_lock_wait=round(phases.lock_wait, 3),
                    commit=round(phases.commit, 3),
                    paths=0 if pending.full else len(pending.paths),
                    queued=self._queue.qsize(),
                )
                self._queue.task_done()
                with self._condition:
                    pending.completion.ok = ok
                    pending.completion.done = True
                    self._release_running(name)

    def wait(self, adapters: Iterable[str] = (), timeout: float = 90.0) -> bool:
        names = set(adapters) or set(self.adapters)
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._condition:
            # Capture the batches visible at entry. Later changes must not
            # extend this caller's barrier indefinitely.
            completions = [self._latest_refresh[name] for name in names if name in self._latest_refresh]
            while any(not item.done for item in completions):
                if self._stop_event.is_set():
                    return False
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
        if self._stop_event.is_set():
            return False
        if not all(item.ok for item in completions):
            return False
        status = self.store.status().get("adapters") or {}
        return all(
            not stripped_text((status.get(name) or {}).get("last_error"))
            for name in names if name not in self._latest_refresh
        )

    def status(self) -> dict[str, Any]:
        with self._condition:
            status = self.store.status(self._running, self._pending)
        status["file_detector"] = (
            self._file_detector.status()
            if self._file_detector is not None
            else {
                "enabled": False,
                "ready": False,
                "watch_count": 0,
                "last_event_at": "",
                "last_error": "",
            }
        )
        status["content_files"] = self._content_files.status() if self._content_files else {"enabled": False, "watch_count": 0}
        return status
