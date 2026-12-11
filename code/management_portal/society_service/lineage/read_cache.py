"""Short lived Lineage read projections, keyed by storage root and actor."""

from __future__ import annotations

from management_common.canonical_json import canonical_json, canonical_json_digest
import hashlib
from dataclasses import dataclass
import os
from _thread import start_new_thread
from queue import Empty, SimpleQueue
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
        self._ttl_seconds = ttl_seconds
        self._max_entries = max_entries
        self._workers: dict[int, SimpleQueue] = {}
        self._records: dict[str, dict[CacheKey, dict[str, Any]]] = {
            "state": {}, "view": {}, "message_counts": {},
        }

    def _start_expiry(self) -> None:
        pid = os.getpid()
        if pid in self._workers:
            return
        wakeup = SimpleQueue()
        if self._workers.setdefault(pid, wakeup) is wakeup:
            # A cache publisher does not join a Thread.start() startup handshake.
            owner = weakref.ref(self, lambda _: wakeup.put(None))
            try:
                start_new_thread(self._expire, (owner, pid, wakeup))
            except RuntimeError:
                self._workers.pop(pid, None)
                raise

    def _purge_expired(self) -> float | None:
        deadline = None
        now = time.monotonic()
        for records in self._records.values():
            for key, slot in records.copy().items():
                if "payload" not in slot:
                    continue
                expires = slot["expires_at"]
                if expires <= now:
                    if records.get(key) is slot:
                        records.pop(key, None)
                elif deadline is None or expires < deadline:
                    deadline = expires
        return deadline

    @staticmethod
    def _expire(owner: weakref.ReferenceType[LineageReadCache], pid: int, wakeup: SimpleQueue) -> None:
        while (cache := owner()) is not None:
            deadline = cache._purge_expired()
            if deadline is None:
                cache._workers.pop(pid, None)
                if any("payload" in slot for records in cache._records.values()
                       for slot in records.copy().values()):
                    cache._start_expiry()
                return
            del cache
            try:
                wakeup.get(timeout=max(0, deadline - time.monotonic()))
            except Empty:
                pass

    def get(self, kind: str, key: CacheKey, fingerprint: object) -> dict[str, Any] | None:
        slot = self._records[kind].get(key)
        if slot and slot["expires_at"] > time.monotonic() and slot.get("fingerprint") == fingerprint:
            return slot.get("payload")
        return None

    def _reserve(self, kind: str, key: CacheKey) -> dict[str, Any]:
        records = self._records[kind]
        slot = {"expires_at": time.monotonic() + self._ttl_seconds}
        records[key] = slot
        if len(records) > self._max_entries:
            oldest = sorted(records.copy().items(), key=lambda item: item[1]["expires_at"])
            for victim, previous in oldest[:max(1, self._max_entries // 4)]:
                if records.get(victim) is previous:
                    records.pop(victim, None)
        return slot

    def load(self, kind: str, key: CacheKey, fingerprint: object,
             build: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        payload = self.get(kind, key, fingerprint)
        if payload is not None:
            return payload
        # Each miss owns a slot. A later miss or invalidation detaches it.
        slot = self._reserve(kind, key)
        try:
            payload = build()
        except BaseException:
            if self._records[kind].get(key) is slot:
                self._records[kind].pop(key, None)
            raise
        slot.update(payload=payload, fingerprint=fingerprint, expires_at=time.monotonic() + self._ttl_seconds)
        self._start_expiry()
        return payload

    def invalidate(self, lineage_id: str) -> None:
        for records in self._records.values():
            for key in records.copy():
                if key[1] == lineage_id:
                    records.pop(key, None)

    def clear(self, kind: str) -> None:
        self._records[kind].clear()
        worker = self._workers.get(os.getpid())
        if worker is not None:
            worker.put(None)

    def diagnostics(self) -> dict:
        """Inspect only this owner's completed cache records, within a budget."""
        now = time.monotonic()
        records = []
        kinds = {}
        for kind, cache in self._records.items():
            slots = [slot for slot in cache.copy().values() if "payload" in slot]
            kinds[kind] = {"entries": len(slots), "expired": sum(s["expires_at"] <= now for s in slots)}
            records.extend(slots)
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

    def project_state():
        ports.project_titles(lineage)
        return lineage

    state = ports.cache.load("state", cache_key, fingerprint, project_state)
    view = ports.cache.load(
        "view", cache_key, fingerprint, lambda: ports.verified_view(ports.clone_json(state), actor_id),
    )
    return ports.clone_json(state), ports.clone_json(view)
