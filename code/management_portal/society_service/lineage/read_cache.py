"""Short lived Lineage read projections, keyed by storage root and actor."""

from __future__ import annotations

from management_common.canonical_json import canonical_json, canonical_json_digest
import hashlib
from dataclasses import dataclass
import threading
import time
import weakref
from management_common.memory_observation import json_footprint
from pathlib import Path
from typing import Any, Callable

from . import state_domains as lineage_state_domains; from ..resident import catalog as resident_catalog, protocol as resident_protocol

CacheKey = tuple[str, str, str]


def cache_key(root: Path, lineage_id: str, actor: str) -> CacheKey:
    return str(root.resolve(strict=False)), lineage_id, actor


def definition_refresh_signature(lineage: dict[str, Any]) -> str:
    """Hash the authored graph and layout without volatile runtime projections."""

    def stable(value: object) -> object:
        if isinstance(value, dict):
            return {
                str(key): stable(item)
                for key, item in value.items()
                if str(key) not in {"checked_at", "refresh_signature"}
            }
        if isinstance(value, list):
            return [stable(item) for item in value]
        return value

    definition = lineage_state_domains.definition_projection(lineage)
    for field in {
        "loop_traversals",
        "program_invoke_wire_runtime",
        "program_event_source_runtime",
        "program_effect_runtime",
        "program_execution_explanations",
        "resident_runtime_observation",
        "refresh_signature",
    }:
        definition.pop(field, None)
    encoded = canonical_json(stable(definition)).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class LineageReadCache:
    def __init__(self, *, ttl_seconds: float = 5.0, max_entries: int = 128) -> None:
        self._lock = threading.RLock()
        self._ttl_seconds = ttl_seconds
        self._max_entries = max_entries
        self._build_locks = weakref.WeakValueDictionary()
        self._expiry_timer: threading.Timer | None = None
        self._expiry_token: object | None = None
        self._records: dict[str, dict[CacheKey, dict[str, Any]]] = {
            "state": {}, "view": {}, "message_counts": {},
        }

    def build_lock(self, kind: str, key: CacheKey) -> threading.RLock:
        # Only equal reads share a calculation lock. The cache-wide lock never
        # covers storage/RPC work; unused calculation locks leave no entries.
        with self._lock:
            lock = self._build_locks.get((kind, key))
            if lock is None:
                lock = threading.RLock()
                self._build_locks[(kind, key)] = lock
            return lock

    @staticmethod
    def _expire(owner: weakref.ReferenceType[LineageReadCache], token: object) -> None:
        cache = owner()
        if cache is None:
            return
        with cache._lock:
            if cache._expiry_token is not token:
                return
            cache._expiry_timer = None
            cache._expiry_token = None
            cache._purge_expired(time.monotonic())
            cache._schedule_expiry()

    def _purge_expired(self, now: float) -> None:
        for cache in self._records.values():
            for key in [key for key, record in cache.items() if record['expires_at'] <= now]:
                del cache[key]

    def _schedule_expiry(self) -> None:
        # At most one timer per cache, holding only a weak owner reference.
        # Expiration must also release projections when a worker goes idle.
        if self._expiry_timer is not None:
            return
        deadline = min((record['expires_at'] for cache in self._records.values()
                        for record in cache.values()), default=None)
        if deadline is not None:
            token = object()
            timer = threading.Timer(max(0.001, deadline - time.monotonic()),
                                    self._expire, args=(weakref.ref(self), token))
            timer.name = 'lineage-read-cache-expiry'
            timer.daemon = True
            self._expiry_timer = timer
            self._expiry_token = token
            timer.start()

    def _cancel_if_empty(self) -> None:
        if not any(self._records.values()) and self._expiry_timer is not None:
            self._expiry_timer.cancel()
            self._expiry_timer = None
            self._expiry_token = None

    def get(self, kind: str, key: CacheKey, fingerprint: object) -> dict[str, Any] | None:
        with self._lock:
            record = self._records[kind].get(key)
            if record and record['expires_at'] <= time.monotonic():
                del self._records[kind][key]
                self._cancel_if_empty()
                return None
            if not record or record.get("fingerprint") != fingerprint:
                return None
            return record

    def put(self, kind: str, key: CacheKey, value: dict[str, Any]) -> None:
        with self._lock:
            self._purge_expired(time.monotonic())
            cache = self._records[kind]
            if key not in cache and len(cache) >= self._max_entries:
                oldest = sorted(cache, key=lambda item: float(cache[item].get("expires_at") or 0))[
                    : max(1, self._max_entries // 4)
                ]
                for item in oldest:
                    cache.pop(item, None)
            cache[key] = {**value, "expires_at": time.monotonic() + self._ttl_seconds}
            self._schedule_expiry()

    def invalidate(self, lineage_id: str) -> None:
        with self._lock:
            for cache in self._records.values():
                for key in [key for key in cache if key[1] == lineage_id]:
                    cache.pop(key, None)
            self._cancel_if_empty()

    def clear(self, kind: str) -> None:
        with self._lock:
            self._records[kind].clear()
            self._cancel_if_empty()

    def diagnostics(self) -> dict:
        """Inspect only this owner's completed cache records, within a budget."""
        now = time.monotonic()
        with self._lock:
            records = [record for cache in self._records.values() for record in cache.values()]
            kinds = {kind: {'entries': len(cache),
                           'expired': sum(record['expires_at'] <= now for record in cache.values())}
                     for kind, cache in self._records.items()}
        return {'kinds': kinds, 'max_entries_per_kind': self._max_entries,
                'ttl_seconds': self._ttl_seconds, **json_footprint(records)}


def definition_fingerprint(
    lineage: dict[str, Any],
    *,
    seed_folder: Callable[[str], Path],
    node_resident_id: Callable[..., str],
) -> tuple[tuple[str, int, int], ...]:
    lineage_id = str(lineage.get("lineage_id") or "")
    canonical_version = ":".join(
        str(lineage.get(field) or 0)
        for field in ("revision", "layout_revision", "runtime_revision")
    )
    fingerprint: list[tuple[str, int, int]] = [
        (f"lineage:{lineage_id}:{canonical_version}", 0, 0),
        # Identity writes may update Resident/Family titles without authoring
        # the graph. Check the canonical definition already read here; a
        # writer's local invalidation cannot reach another reader process.
        (f"definition:{definition_refresh_signature(lineage)}", 0, 0),
    ]
    # Invocation history changes independently of relation-work revisions.
    observations = [(node.get("id"), node.get("status"), node.get("last_execution"))
                    for node in lineage.get("nodes") or [] if isinstance(node, dict)]
    digest = canonical_json_digest(observations, ensure_ascii=True, compact=False)
    fingerprint.append((f"resident-observations:{digest}", 0, 0))
    paths: list[Path] = []
    for component in (lineage.get("program") or {}).get("components") or []:
        if not isinstance(component, dict) or str(component.get("kind") or "") != "seed":
            continue
        rel_path = str((component.get("config") or {}).get("artifact_path") or "").strip()
        if not rel_path:
            continue
        try:
            folder = seed_folder(lineage_id)
        except ValueError:
            continue
        candidate = (folder / rel_path).resolve(strict=False)
        try:
            candidate.relative_to(folder)
        except ValueError:
            continue
        paths.append(candidate)
    for path in paths:
        try:
            stat = path.stat()
            fingerprint.append((str(path), stat.st_mtime_ns, stat.st_size))
        except OSError:
            fingerprint.append((str(path), 0, 0))
    from management_portal.execution.transport import ExecutionServiceUnavailable, ExecutionResponseUnknown
    try:
        state_snapshots = resident_protocol.read_resident_state_snapshots([
            node_resident_id(node)
            for node in lineage.get("nodes") or []
            if isinstance(node, dict) and node_resident_id(node)
        ])
    except (ExecutionServiceUnavailable, ExecutionResponseUnknown):
        # A failed runtime observation invalidates a healthy cached view but
        # does not prevent reading the independently authorized definition.
        fingerprint.append(("resident-state:unavailable", 0, 0))
        return tuple(fingerprint)
    fingerprint.extend(
        (f"resident-state:{resident_id}", int(snapshot.get("cursor") or 0), 0)
        for resident_id, snapshot in sorted(state_snapshots.items())
    )
    return tuple(fingerprint)


@dataclass(frozen=True)
class ReadProjectionPorts:
    safe_actor: Callable[[str], str]
    snapshot_for_read: Callable[[str, str], dict[str, Any]]
    cache_key: Callable[[str, str], CacheKey]
    fingerprint: Callable[[dict[str, Any]], object]
    cache: LineageReadCache
    clone_json: Callable[[dict[str, Any]], dict[str, Any]]
    project_titles: Callable[[dict[str, Any]], None]
    verified_view: Callable[[dict[str, Any], str], dict[str, Any]]


def current_lineage_view_for_read(
    lineage_id: str,
    actor: str,
    *,
    ports: ReadProjectionPorts,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Reuse projections only while their complete live-fact fingerprint matches."""
    actor_id = ports.safe_actor(actor)
    lineage = ports.snapshot_for_read(lineage_id, actor_id)
    cache_key = ports.cache_key(lineage_id, actor_id)
    fingerprint = ports.fingerprint(lineage)
    cached = ports.cache.get("state", cache_key, fingerprint)
    if cached:
        lineage = ports.clone_json(cached["lineage"])
    else:
        ports.project_titles(lineage)
        ports.cache.put("state", cache_key, {
            "fingerprint": fingerprint, "lineage": ports.clone_json(lineage),
        })
    cached = ports.cache.get("view", cache_key, fingerprint)
    if cached:
        return lineage, ports.clone_json(cached["view"])
    view = ports.verified_view(lineage, actor_id)
    ports.cache.put("view", cache_key, {"fingerprint": fingerprint, "view": ports.clone_json(view)})
    return lineage, view
