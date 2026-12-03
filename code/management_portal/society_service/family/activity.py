"""Family-wide display activity, independent of any facade request's lifecycle."""
from __future__ import annotations

from typing import Any, Mapping

from . import roster, storage as family_storage
from .relay_reference import MAX_RELAY_HOPS
from ..resident import conversation_stream as resident_conversation_stream, lineage as resident_lineage
from ..state_store import get_lineage_data_store
from ..resident import conversation_records as resident_conversation_records


class _FamilyRead:
    """One read's indexed rosters and records; no persistent or quota cache."""

    def __init__(self, resident_ids: list[str], *, records: Mapping[str, dict[str, Any]] | None = None) -> None:
        self.store = get_lineage_data_store()
        self.records: dict[str, dict[str, Any]] = dict(records or {})
        self.rosters: dict[str, list[str]] = {}
        self.facades = roster.facade_ids(self.records)
        self.load_records(resident_ids)

    def load_records(self, resident_ids: list[str]) -> None:
        # The walk reads only whether a Resident is live and its Family role:
        # identity records, without resolving every member's Workspace paths.
        missing = [item for item in resident_ids if item not in self.records]
        if missing:
            found = {resident_lineage.resident_id(record): record
                     for record in self.store.resident_identity_records(missing)}
            self.facades.update(roster.facade_ids(found))
            self.records.update(dict.fromkeys(missing, {}))
            self.records.update(found)

    def load_trees(self, roots):
        pending = set(roots)
        visited = set()
        while pending:
            self.load_records(list(pending))
            families = {roster.facade_configuration(self.records[rid]).get("family_id")
                        for rid in pending & self.facades if not self.records[rid].get("deleted_at")}
            missing = families - self.rosters.keys() - {None}
            if missing:
                with self.store.database.read() as connection:
                    self.rosters.update(roster.activity_participants(connection, missing))
            visited.update(pending)
            pending = {rid for fid in missing for rid in self.rosters[fid]} - visited

    def tree(self, facade_id: str) -> set[str]:
        found = set()
        pending = [facade_id]
        while pending:
            rid = pending.pop()
            record = self.records[rid]
            if rid in found or not record or record.get("deleted_at"):
                continue
            found.add(rid)
            if rid in self.facades:
                pending.extend(self.rosters.get(roster.facade_configuration(record).get("family_id"), ()))
        return found


def project_states(
    snapshots: Mapping[str, dict[str, Any]],
    *, resident_records: Mapping[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Attach display counts without changing work state, input IDs or controls.

    Read member states in one batch, reusing states the caller already read.
    Nested Family facades contribute their waiting requests, while executing
    Residents are counted once. Trashed Residents never contribute.
    """
    result = dict(snapshots)
    view = _FamilyRead(list(snapshots), records=resident_records)
    view.load_trees(snapshots.keys() & view.facades)
    trees = {resident_id: view.tree(resident_id) for resident_id in snapshots
             if resident_id in view.facades}
    if not trees:
        return result
    missing = set().union(*trees.values()) - snapshots.keys()
    states = {rid: snapshot.get("state") or {} for rid, snapshot in snapshots.items()}
    if missing:
        states.update(resident_conversation_stream.get_repository().states(sorted(missing)))
    for facade_id, participants in trees.items():
        running = queued = 0
        for resident_id in participants:
            state = states.get(resident_id) or {}
            work_state = state.get("work_state")
            if resident_id not in view.facades:
                running += work_state in {"running", "stopping"}
            queued += max(int(state.get("queued_count") or 0), int(work_state == "queued"))
        activity = {"work_state": "running" if running else "queued" if queued else "idle",
                    "running_count": running, "queued_count": queued}
        snapshot = snapshots[facade_id]
        result[facade_id] = {**snapshot, "state": {**(snapshot.get("state") or {}), "family_activity": activity}}
    return result


def projection_targets(event: Mapping[str, Any]) -> list[str]:
    """Wake facade viewers for any participant's work/queue transition."""
    if event.get("event_type") not in {resident_conversation_records.STATE_CHANGED,
                                      resident_conversation_records.QUEUE_CHANGED}:
        return []
    resident_id = str(event.get("resident_id") or "")
    if not resident_id:
        return []
    with get_lineage_data_store().database.read() as connection:
        return sorted({item["facade_id"] for item in family_storage.families_around(
            connection, resident_id, max_hops=MAX_RELAY_HOPS,
        ) if item["facade_id"] != resident_id})
