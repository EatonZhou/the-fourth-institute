"""Retention of Harness evidence and unreferenced recall artifacts."""
from __future__ import annotations

import time
from functools import partial
from itertools import islice
from pathlib import Path

from .artifacts import HarnessArtifactStore
from .reference_index import check_references, indexes_valid, reference_session

def retention_seconds() -> float:
    """The administrator's Harness retention period (Portal Management → 执行设置)."""
    from ..service_settings import ExecutionSettings
    return ExecutionSettings().get()["harness_retention_days"] * 86400.0


def prune_artifacts(agent_data, root: Path, *, retention: float, now: float | None = None, limit: int = 256) -> int:
    """Remove bounded batches of expired artifacts absent from retained records."""
    before = (time.time() if now is None else now) - retention
    store = HarnessArtifactStore(root)
    candidates = store.expired_handles(before=before)
    batch = list(islice(candidates, min(32, max(1, limit))))
    if not batch:
        return 0
    removed = 0
    with reference_session(agent_data.database) as connection:
        if not indexes_valid(connection):
            return 0
        check = partial(check_references, connection)
        while batch:
            count = store.prune_checked(batch, before=before, check=check)
            if count is None:
                break
            removed += count
            batch = list(islice(candidates, min(32, max(1, limit) - removed)))
    return removed


def maintain(agent_data) -> None:
    from ..config import execution_state_root
    from .effectiveness import HarnessEffectivenessStore
    from .evolution import HarnessEvolutionStore
    retention = retention_seconds()
    before = time.time() - retention
    HarnessEffectivenessStore.shared().prune(before=before)
    # Hourly collection prunes recorded calls only while recording is on.
    HarnessEvolutionStore().write_turn_calls([], keep_since=before)
    prune_artifacts(agent_data, execution_state_root() / "harness-artifacts", retention=retention)
