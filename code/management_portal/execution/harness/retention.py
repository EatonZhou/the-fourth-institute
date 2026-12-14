"""Retention of unreferenced Harness recall artifacts."""
from __future__ import annotations

import time
from dataclasses import dataclass
from functools import partial
from itertools import islice
from pathlib import Path

import psycopg

from .artifacts import HarnessArtifactStore
from .reference_index import (
    LOOKUP_TIMEOUT_MS, ReferenceIndexesUnavailable, check_references,
    indexes_valid, lookup_references, reference_session,
)


@dataclass
class CleanupStats:
    examined: int = 0
    referenced: int = 0
    candidates: int = 0
    candidate_bytes: int = 0
    referenced_at_recheck: int = 0
    renewed_or_gone: int = 0
    removed: int = 0
    removed_bytes: int = 0
    stopped: str = "complete"


def retention_seconds() -> float:
    """The administrator's Harness retention period (Portal Management → 执行设置)."""
    from ..service_settings import ExecutionSettings
    return ExecutionSettings().get()["harness_retention_days"] * 86400.0


def collect_artifacts(agent_data, root: Path, *, retention: float, now: float | None = None,
                      limit: int = 256, known_references: set[str] | None = None) -> CleanupStats:
    """Discover without excluding writers. Fence only the final check and unlinks."""
    before = (time.time() if now is None else now) - retention
    store = HarnessArtifactStore(root)
    # Only positive lookups are remembered. A missing reference must still
    # pass the locked database and file checks immediately before deletion.
    if known_references is None:
        known_references = set()
    expired = ((handle, size) for handle, size in store.expired_files(before=before)
               if handle not in known_references)
    stats = CleanupStats()
    batch = list(islice(expired, min(32, max(0, limit))))
    if not batch:
        return stats
    with reference_session(agent_data.database) as connection:
        if not indexes_valid(connection):
            stats.stopped = "indexes_unavailable"
            return stats
        candidates = []
        try:
            while batch:
                sizes = dict(batch)
                with connection.transaction():
                    references = lookup_references(connection, list(sizes), timeout_ms=LOOKUP_TIMEOUT_MS)
                known_references.update(references)
                unreferenced = [handle for handle in sizes if handle not in references]
                candidates.extend(unreferenced)
                stats.examined += len(batch)
                stats.referenced += len(references)
                stats.candidates += len(unreferenced)
                stats.candidate_bytes += sum(sizes[handle] for handle in unreferenced)
                # Referenced files cost a lookup too. The next pass skips
                # confirmed references and rechecks every unlinked candidate.
                remaining = limit - stats.examined
                if not remaining:
                    stats.stopped = "limit"
                    break
                batch = list(islice(expired, min(32, remaining)))
            if candidates:
                markers = store.scope_markers(set(candidates))
                check = partial(check_references, connection)
                for start in range(0, len(candidates), 32):
                    batch = candidates[start:start + 32]
                    count, size, kept = store.prune_checked(batch, before=before, markers=markers, check=check)
                    stats.removed += count
                    stats.removed_bytes += size
                    stats.referenced_at_recheck += kept
                    stats.renewed_or_gone += len(batch) - count - kept
        except ReferenceIndexesUnavailable:
            stats.stopped = "indexes_unavailable"
        except psycopg.errors.LockNotAvailable:
            stats.stopped = "writer_busy"
        except psycopg.errors.QueryCanceled:
            stats.stopped = "lookup_cancelled"
    return stats


def maintain(agent_data, known_references: set[str]) -> CleanupStats:
    from ..config import execution_state_root
    return collect_artifacts(agent_data, execution_state_root() / "harness-artifacts",
                             retention=retention_seconds(), known_references=known_references)
