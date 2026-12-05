"""Wait on committed changes while keeping streaming heartbeats independent of database reads."""
from __future__ import annotations

import time

from management_common.portal.database import _database_schema
from management_common.state.notifications import RECONCILE_SECONDS, generations
from management_common.state.registry import Notification, StateDeclaration, Table


from .lineage.snapshot_cache import with_snapshot_sources

SOCIETY_STATE = with_snapshot_sources(StateDeclaration(
    "SocietyService",
    tables=(
        Table("society.lineages", "business", "keep", ("directory_json",)),
        Table("society.trigger_paths", "history", "keep"),
        Table("society.trigger_path_work", "runtime", "clear"),
        Table("society.blackboard_entries", "business", "clear"),
    ),
    notifications=(
        Notification("society.lineages", "home_scheduled", "lineage_id", ("revision", "runtime_revision")),
        Notification("society.trigger_paths", "home_scheduled_path", "lineage_id", ("status", "revision")),
        Notification("society.trigger_path_work", "home_scheduled_path", "lineage_id", ("checkpoint_json",)),
        Notification("society.lineages", "lineage", maintained_by="snapshot_lineages_changed"),
        Notification("society.trigger_paths", "trigger_path", "trigger_path_id", ("revision", "status"), "revision"),
        Notification("society.trigger_path_work", "trigger_path", "trigger_path_id", ("checkpoint_json",)),
        Notification("society.blackboard_entries", "board", "board_id",
                     ("seq", "entry_id", "author_id", "created_at", "kind", "body", "data_json", "refs_json",
                      "supersedes", "expires_at", "retracted", "retracted_at", "size_bytes")),
    ),
))


def snapshot(*subjects):
    clock = generations()
    schema = _database_schema("society")
    return clock, clock.snapshot(*(f"{schema}:{domain}:{key}" for domain, key in subjects))


def wait(snapshot, last_yield, heartbeat, stopping):
    clock, token = snapshot
    if token is None:
        return stopping(4.0)
    reconcile_at = time.monotonic() + RECONCILE_SECONDS
    while clock.current(token):
        if stopping(0):
            return True
        now = time.monotonic()
        if now >= reconcile_at:
            break
        remaining = last_yield + heartbeat - now
        if remaining <= 0:
            yield []
            last_yield = time.monotonic()
        elif clock.wait(token, min(remaining, reconcile_at - now, 0.5)):
            break
    return stopping(0)
