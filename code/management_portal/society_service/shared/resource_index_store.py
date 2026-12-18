"""The resource index store: records held in memory and persisted per adapter, queried with current facts."""
from __future__ import annotations
from management_common.clock import utc_now_iso

import json
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterable

from management_common.json_columns import json_text
from management_common.location_records import located_record
from management_common.portal.database import portal_database
from management_portal.resources import timing
from management_common.text_values import stripped_text
from management_portal.resources.contracts import INDEX_ONLY_FIELDS, ResourceQuery
from management_portal.resources.index import ResourceRecordsProjector
from management_portal.resources.query import (
    filter_query_candidates,
    prefilter_query_candidates,
    query_records,
    readable_flags,
    score_id_title,
)
from management_portal.resources.portal import portal_url_for_resource
from management_portal.resources.schema import RESOURCE_INDEX_SCHEMA
from management_portal.resources.config import resource_database_schema
from management_portal.resources.timing import ReportingLock

from management_portal.resources.resource_index_records import _json_value, _validate_record, ChangeSet


SCHEMA = RESOURCE_INDEX_SCHEMA
RESOURCE_INDEX_STORE_SCHEMA = "tfi.resource-index-store"


# A query slower than this reports its step timings (see resources/timing.py).
SLOW_QUERY_SECONDS = 0.3


PROJECT_CHANGE_BATCH_SIZE = 256


def _source_moment(record: dict[str, Any]) -> str:
    return str((record.get("source") or {}).get("modified_at") or "")


def _project_change_batches(
    records: list[dict[str, Any]], *, projector_preserves_time: bool,
) -> Iterator[tuple[list[dict[str, Any]], str | None]]:
    """Yield candidates and an upper bound on all remaining source timestamps."""
    from management_portal.society_service import business_fact_views

    if not projector_preserves_time:
        # An arbitrary caller's projector may even reorder or replace records.
        yield records, None
        return
    # Family projection replaces the entire source, including modified_at.
    # Future domain types also need their facts before using any time bound.
    unbounded_types = business_fact_views.PROJECTED_RESOURCE_TYPES - {"resident", "lineage", "workspace"}
    ordered, unbounded = [], []
    for row in records:
        if row["resource_type"] in unbounded_types:
            unbounded.append(row)
        else:
            ordered.append(row)
    for start in range(0, len(unbounded), PROJECT_CHANGE_BATCH_SIZE):
        yield unbounded[start:start + PROJECT_CHANGE_BATCH_SIZE], None
    ordered.sort(key=_source_moment, reverse=True)
    for start in range(0, len(ordered), PROJECT_CHANGE_BATCH_SIZE):
        yield ordered[start:start + PROJECT_CHANGE_BATCH_SIZE], _source_moment(ordered[start])


class AdapterRecordsSnapshot(Sequence):
    """Pinned replaced-only index records; adapters receive detached dicts lazily.

    Full-history adapters can still iterate the complete ordered sequence.
    Adapters ignoring history pay no JSON copy cost. Publication comparison
    uses pristine pinned records, independent of adapter edits to its copies.
    """
    def __init__(self, records):
        self._records = {r['resource_id']: r for r in records}
        self._ids = None
        self._copies = {}

    def __len__(self):
        return len(self._records)

    def __getitem__(self, index):
        if self._ids is None:
            self._ids = sorted(self._records)
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(len(self)))]
        identity = self._ids[index]
        if identity not in self._copies:
            self._copies[identity] = _json_value(self._records[identity])
        return self._copies[identity]

    def records_by_id(self, identities):
        return {rid: _json_value(self._records[rid]) for rid in identities if rid in self._records}

    def source_paths(self):
        return {path for record in self._records.values()
                if (path := stripped_text((record.get('source') or {}).get('path')))}

    def projected_records(self, fields):
        """Detached owner-declared fields for source resolution, not scanning.

        Field paths are explicit tuples. Missing fields stay absent, and
        nested JSON values are copied so the adapter cannot mutate the index.
        Ordering is irrelevant to this path-set projection.
        """
        fields = tuple(fields)
        if any(not path or not all(isinstance(key, str) and key for key in path) for path in fields):
            raise ValueError('Invalid adapter source resolution field')
        for record in self._records.values():
            projected = {}
            for path in fields:
                value = record
                for key in path:
                    if not isinstance(value, dict) or key not in value:
                        break
                    value = value[key]
                else:
                    target = projected
                    for key in path[:-1]:
                        target = target.setdefault(key, {})
                    target[path[-1]] = _json_value(value)
            yield projected


def _resolved_source_path(raw_path: str) -> str:
    return str(Path(raw_path).expanduser().resolve(strict=False))


def install_index_schema() -> None:
    database = portal_database(schema=resource_database_schema())
    with database.install_schema() as connection:
        # Serialize explicit current-shape installation across
        # processes. Existing index tables need neither DDL nor a matching
        # format label; their actual reads/writes expose missing structure.
        existing = connection.execute(
            "SELECT to_regclass('resource_index_records') AS records, "
            "to_regclass('resource_index_adapters') AS adapters"
        ).fetchone()
        if all(existing[name] is None for name in ('records', 'adapters')):
            connection.executescript(
                """
                CREATE TABLE resource_index_records (
                    resource_id TEXT PRIMARY KEY,
                    adapter TEXT NOT NULL,
                    record_json JSONB NOT NULL
                );
                CREATE INDEX resource_index_records_adapter_idx
                    ON resource_index_records(adapter, resource_id);
                CREATE TABLE resource_index_adapters (
                    adapter TEXT PRIMARY KEY,
                    content_changed_at text NOT NULL DEFAULT '', status_json JSONB
                );
                """
            )


        from management_portal.resources.resource_index_paper_changes import install as install_paper_changes
        install_paper_changes(connection)


class IndexStore:
    """Thread-safe projection store with atomic per-adapter publication."""

    def __init__(self) -> None:
        self.database = portal_database(schema=resource_database_schema())
        from management_portal.resources.resource_types import ResourceTypes
        self.resource_types = ResourceTypes()
        self._lock = ReportingLock("resource index")
        self._persist_lock = threading.Lock()
        self._records: dict[str, dict[str, Any]] = {}
        self._type_ids: dict[str, dict[str, None]] = {}
        self._adapter_ids: dict[str, set[str]] = {}
        self._adapter_status: dict[str, dict[str, Any]] = {}
        self._index_updated_at = ""
        self._change_generation = 0
        # A committed one-resource projection must survive scans which began
        # before that commit, even when their snapshot is published later.
        self._direct_revisions: dict[str, dict[str, int]] = {}
        self._persisted_generation = 0
        self._dirty_upserts: set[str] = set()
        self._dirty_deletes: set[str] = set()
        self._dirty_adapters: set[str] = set()
        self._deleted_adapters: dict[str, str] = {}
        # Health observations may advance in memory between durable checks.
        # Restarting from the older cursor repeats a scan, never skips one.
        self._checkpoints: dict[str, tuple[float, dict[str, Any]]] = {}
        self._load_database()

    @contextmanager
    def _connect(self) -> Iterator[Any]:
        with self.database.connect() as connection:
            yield connection

    def _load_database(self) -> None:
        records: dict[str, dict[str, Any]] = {}
        adapter_ids: dict[str, set[str]] = {}
        status: dict[str, dict[str, Any]] = {}
        index_updated_at = ""
        with self._connect() as connection:
            record_rows = connection.execute(
                "SELECT resource_id, adapter, record_json FROM resource_index_records"
            ).fetchall()
            adapter_rows = connection.execute(
                "SELECT adapter, status_json FROM resource_index_adapters WHERE status_json IS NOT NULL"
            ).fetchall()
            updated_row = connection.execute(
                "SELECT max(content_changed_at) AS value FROM resource_index_adapters"
            ).fetchone()
        try:
            for row in record_rows:
                raw = located_record(row["record_json"])
                if not isinstance(raw, dict):
                    raise ValueError("invalid persisted resource record")
                adapter = stripped_text(row["adapter"])
                record = _validate_record(raw, adapter)
                resource_id = record["resource_id"]
                if resource_id in records:
                    raise ValueError(f"duplicate persisted resource id: {resource_id}")
                records[resource_id] = record
                adapter_ids.setdefault(adapter, set()).add(resource_id)
            for row in adapter_rows:
                value = located_record(row["status_json"])
                if not isinstance(value, dict):
                    raise ValueError("invalid resource adapter status")
                status[str(row["adapter"])] = value
            index_updated_at = str(updated_row["value"] or "") if updated_row else ""
        except (ValueError, json.JSONDecodeError) as exc:
            raise RuntimeError("ResourceService index database is corrupt") from exc
        with self._lock:
            self._records = records
            self._type_ids = {}
            for resource_id, record in records.items():
                self._type_ids.setdefault(record["resource_type"], {})[resource_id] = None
            self._adapter_ids = adapter_ids
            self._adapter_status = _json_value(status)
            self._index_updated_at = index_updated_at

    def _persist(self) -> None:
        """Write pending index changes; readers keep the in-memory index meanwhile.

        The pending changes are taken under the index lock, which is released
        before the database write: queries, gets and change routing would
        otherwise wait for the write and for the schema-wide advisory lock it
        shares with the other Portal instance.  A change made during the write
        marks itself pending again with a newer generation and is written by
        the next call; a failed write puts back what it did not persist.
        """

        with self._persist_lock:
            with self._lock:
                generation = self._change_generation
                if generation <= self._persisted_generation:
                    return
                # Entries are replaced, never mutated. Capture the exact versions
                # here, then release readers before path resolution and encoding.
                upserts = {k: self._records[k] for k in self._dirty_upserts if k in self._records}
                adapters = {k: self._adapter_status[k] for k in self._dirty_adapters if k in self._adapter_status}
                deletes, self._dirty_deletes = self._dirty_deletes, set()
                deleted_adapter_names, self._deleted_adapters = self._deleted_adapters, {}
                self._dirty_upserts.clear()
                self._dirty_adapters.clear()
            try:
                records = [
                    (key, stripped_text((record.get("source") or {}).get("adapter")),
                     json_text(record, ensure_ascii=False, separators=(",", ":")))
                    for key, record in sorted(upserts.items())
                ]
                deleted_ids = sorted(deletes)
                statuses = [
                    (name, status.get("last_content_change", ""),
                     json_text(status, ensure_ascii=False, separators=(",", ":")))
                    for name, status in sorted(adapters.items())
                ]
                with self._connect() as connection:
                    # Checkpoints participate in the same publication order as
                    # adapter retirement and direct record writes.
                    connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(current_schema(), 0))")
                    connection.executemany(
                        'DELETE FROM resource_index_records WHERE resource_id = %s',
                        ((resource_id,) for resource_id in deleted_ids),
                    )
                    connection.executemany(
                        '\n                        INSERT INTO resource_index_records\n                            (resource_id, adapter, record_json)\n                        VALUES (%s, %s, %s)\n                        ON CONFLICT(resource_id) DO UPDATE SET\n                            adapter = excluded.adapter,\n                            record_json = excluded.record_json\n                        ',
                        records,
                    )
                    connection.executemany(
                        """UPDATE resource_index_adapters SET status_json=NULL,
                           content_changed_at=greatest(content_changed_at,%s) WHERE adapter=%s""",
                        ((stamp, adapter) for adapter, stamp in sorted(deleted_adapter_names.items())),
                    )
                    connection.executemany(
                        """INSERT INTO resource_index_adapters AS current(adapter,content_changed_at,status_json)
                           VALUES (%s,%s,%s) ON CONFLICT(adapter) DO UPDATE SET
                           content_changed_at=greatest(current.content_changed_at,excluded.content_changed_at),
                           status_json=excluded.status_json""",
                        statuses,
                    )
                    connection.commit()
            except BaseException:
                with self._lock:
                    # A change made during the write is newer than what failed.
                    self._dirty_upserts.update(upserts.keys() - self._dirty_deletes)
                    self._dirty_deletes.update(deletes - self._dirty_upserts)
                    self._dirty_adapters.update(adapters.keys() - self._deleted_adapters.keys())
                    for name in deleted_adapter_names.keys() - self._dirty_adapters:
                        self._deleted_adapters.setdefault(name, deleted_adapter_names[name])
                raise
            with self._lock:
                self._persisted_generation = max(
                    self._persisted_generation,
                    generation,
                )

    def _mark_records_dirty(
        self,
        *,
        upserts: Iterable[str] = (),
        deletes: Iterable[str] = (),
    ) -> None:
        for resource_id in upserts:
            self._dirty_deletes.discard(resource_id)
            self._dirty_upserts.add(resource_id)
        for resource_id in deletes:
            self._dirty_upserts.discard(resource_id)
            self._dirty_deletes.add(resource_id)

    def _mark_adapters_dirty(
        self,
        *,
        upserts: Iterable[str] = (),
        deletes: Iterable[str] = (),
    ) -> None:
        for adapter in upserts:
            self._deleted_adapters.pop(adapter, None)
            self._dirty_adapters.add(adapter)
        for adapter in deletes:
            self._dirty_adapters.discard(adapter)
            self._deleted_adapters.setdefault(adapter, "")

    def flush(self) -> None:
        self._persist()

    def adapter_source_state(self, adapter: str) -> dict[str, Any]:
        with self._lock:
            status = self._adapter_status.get(adapter) or {}
            state = status.get("source_state")
            return _json_value(state) if isinstance(state, dict) else {}

    def adapter_has_snapshot(self, adapter: str) -> bool:
        with self._lock:
            status = self._adapter_status.get(adapter) or {}
            return bool(stripped_text(status.get("last_success_at")))

    def adapter_records_snapshot(self, adapter: str) -> AdapterRecordsSnapshot:
        """Capture references under the lock; never expose stored dictionaries."""
        with self._lock:
            records = tuple(self._records[rid] for rid in self._adapter_ids.get(adapter) or ()
                            if rid in self._records)
        return AdapterRecordsSnapshot(records)

    def records_for_adapter(self, adapter: str) -> list[dict[str, Any]]:
        # Stored records are replaced, never changed in place, so the copies
        # are made after the lock is released: copying a large adapter's
        # records takes a quarter of a second, and every get and change
        # routing would wait for it.
        with self._lock:
            records = [
                record
                for resource_id in self._adapter_ids.get(adapter) or ()
                if (record := self._records.get(resource_id)) is not None
            ]
        records.sort(key=lambda record: record["resource_id"])
        return [_json_value(record) for record in records]

    def discard_inactive_adapters(
        self,
        active_adapters: Iterable[str],
        *,
        persist: bool = True,
    ) -> dict[str, Any]:
        active = {stripped_text(value) for value in active_adapters if stripped_text(value)}
        with self._lock:
            stale = (set(self._adapter_ids) | set(self._adapter_status)) - active
            if not stale:
                return {"adapters": [], "deleted": 0}
            deleted_ids = {
                resource_id
                for resource_id, record in self._records.items()
                if stripped_text((record.get("source") or {}).get("adapter")) in stale
            }
            changed_adapters = {self._records[key]["source"]["adapter"] for key in deleted_ids}
            if changed_adapters:
                self._index_updated_at = utc_now_iso()
            for adapter in stale:
                previous = self._adapter_status.get(adapter) or {}
                self._deleted_adapters[adapter] = (self._index_updated_at if adapter in changed_adapters
                                                   else previous.get("last_content_change", ""))
            for resource_id in deleted_ids:
                previous = self._records.pop(resource_id, None)
                if previous:
                    self._type_ids[previous["resource_type"]].pop(resource_id, None)
            for adapter in stale:
                self._adapter_ids.pop(adapter, None)
                self._adapter_status.pop(adapter, None)
            self._mark_records_dirty(deletes=deleted_ids)
            self._mark_adapters_dirty(deletes=stale)
            self._change_generation += 1
        if persist:
            self._persist()
        return {"adapters": sorted(stale), "deleted": len(deleted_ids)}

    def apply(
        self, changes: ChangeSet, *, persist: bool = True,
        scan_started_generation: int | None = None,
        direct: bool = False,
    ) -> dict[str, Any]:
        adapter = stripped_text(changes.adapter)
        if not adapter:
            raise ValueError("adapter name required")
        resource_errors = [
            dict(item)
            for item in changes.source_state.get("resource_errors") or []
            if isinstance(item, dict)
        ]
        validated, protected_ids = self._validated_upserts(changes, adapter, resource_errors)
        delete_ids = self._conflict_free_deletes(changes, set(validated) | protected_ids, resource_errors)

        now = utc_now_iso()
        with self._lock:
            self._checkpoints.pop(adapter, None)
            if scan_started_generation is not None:
                self._drop_newer_direct_changes(adapter, scan_started_generation, validated, delete_ids)
            current_ids = set(self._adapter_ids.get(adapter) or set())
            self._drop_foreign_resources(adapter, validated, delete_ids, resource_errors)
            effective_deletes = delete_ids & current_ids
            added_ids = set(validated) - current_ids
            updated_ids = set(validated) & current_ids
            owned_after = (current_ids - effective_deletes) | set(validated)
            previous = self._adapter_status.get(adapter) or {}
            source_state = {
                **changes.source_state,
                "resource_error_count": len(resource_errors),
            }
            if resource_errors:
                source_state["resource_errors"] = resource_errors[:100]
            else:
                source_state.pop("resource_errors", None)
            changed = bool(effective_deletes) or any(self._records.get(key) != value for key,value in validated.items())
            if changed:
                self._replace_records(validated, effective_deletes, now)
            self._adapter_ids[adapter] = owned_after
            self._adapter_status[adapter] = {
                **previous,
                "last_content_change": now if changed else previous.get("last_content_change", ""),
                "last_checked_at": now,
                "last_success_at": now,
                "last_error": "",
                "resource_error_count": len(resource_errors),
                "resource_count": len(owned_after),
                "source_state": _json_value(source_state),
                "last_changes": {
                    "added": sorted(added_ids)[:100],
                    "deleted": sorted(effective_deletes)[:100],
                    "added_count": len(added_ids),
                    "updated_count": len(updated_ids),
                    "deleted_count": len(effective_deletes),
                },
            }
            self._mark_records_dirty(
                upserts=validated,
                deletes=effective_deletes,
            )
            self._mark_adapters_dirty(upserts=(adapter,))
            self._change_generation += 1
            if direct:
                revisions = self._direct_revisions.setdefault(adapter, {})
                for resource_id in set(validated) | delete_ids:
                    revisions[resource_id] = self._change_generation
            index_updated_at = self._index_updated_at
        if persist:
            self._persist()
        return {
            "adapter": adapter,
            "upserted": len(validated),
            "deleted": len(effective_deletes),
            "upserted_ids": sorted(validated),
            "deleted_ids": sorted(effective_deletes),
            "resource_error_count": len(resource_errors),
            "resource_count": len(owned_after),
            "index_updated_at": index_updated_at,
        }

    def apply_batch(self, changes: Iterable[ChangeSet], *, direct: bool = False) -> dict[str, Any]:
        """Publish multiple adapter summaries atomically, then persist once.

        Preflight the entire batch before changing memory. The common lock
        excludes queries and scan publication until every owner is updated;
        the existing persistence transaction writes all owners together.
        """
        changes = list(changes)
        if not changes:
            raise ValueError('Index batch requires changes')
        seen: set[str] = set()
        with self._lock:
            for change in changes:
                adapter = stripped_text(change.adapter)
                if not adapter:
                    raise ValueError('adapter name required')
                errors: list[dict[str, Any]] = []
                validated, protected = self._validated_upserts(change, adapter, errors)
                deletes = self._conflict_free_deletes(change, set(validated) | protected, errors)
                self._drop_foreign_resources(adapter, validated, deletes, errors)
                ids = set(validated) | deletes
                if errors or len(validated) != len(change.upserts) or seen & ids:
                    raise ValueError('Index batch contains invalid or conflicting resources')
                seen.update(ids)
            results = [self.apply(change, persist=False, direct=direct) for change in changes]
        self._persist()
        return {
            'results': results,
            'upserted_ids': sorted(rid for result in results for rid in result['upserted_ids']),
            'deleted_ids': sorted(rid for result in results for rid in result['deleted_ids']),
            'upserted': sum(result['upserted'] for result in results),
            'deleted': sum(result['deleted'] for result in results),
        }

    def _validated_upserts(
        self, changes: ChangeSet, adapter: str, resource_errors: list[dict[str, Any]],
    ) -> tuple[dict[str, dict[str, Any]], set[str]]:
        """The ChangeSet's valid records of enabled types, and the IDs no delete may touch.

        An invalid or duplicated record becomes a resource error; its ID stays
        protected so that the same ChangeSet cannot delete it either.
        """
        if not changes.upserts:
            return {}, set()
        validated: dict[str, dict[str, Any]] = {}
        enabled_types = self.resource_types.enabled_types()
        protected_ids: set[str] = set()
        for raw in changes.upserts:
            raw_id = stripped_text(raw.get("resource_id")) if isinstance(raw, dict) else ""
            try:
                record = _validate_record(raw, adapter)
                if record['resource_type'] not in enabled_types:
                    continue
                resource_id = record["resource_id"]
                if resource_id in validated:
                    validated.pop(resource_id, None)
                    protected_ids.add(resource_id)
                    raise ValueError(
                        f"adapter {adapter} produced duplicate id {resource_id}"
                    )
                validated[resource_id] = record
            except Exception as exc:
                if raw_id:
                    protected_ids.add(raw_id)
                resource_errors.append(
                    {
                        "resource_id": raw_id,
                        "error": str(exc)[:1000],
                    }
                )
        return validated, protected_ids

    @staticmethod
    def _conflict_free_deletes(
        changes: ChangeSet, upserted_ids: set[str], resource_errors: list[dict[str, Any]],
    ) -> set[str]:
        """The ChangeSet's delete IDs, less those it also upserts (each a resource error)."""
        delete_ids = {stripped_text(value) for value in changes.deletes if stripped_text(value)}
        conflicts = delete_ids & upserted_ids
        for resource_id in sorted(conflicts):
            delete_ids.discard(resource_id)
            resource_errors.append(
                {
                    "resource_id": resource_id,
                    "error": "ChangeSet cannot upsert and delete the same resource",
                }
            )
        return delete_ids

    def _drop_newer_direct_changes(
        self, adapter: str, scan_started_generation: int,
        validated: dict[str, dict[str, Any]], delete_ids: set[str],
    ) -> None:
        """Leave out what a direct change applied after the scan started (the lock is held)."""
        newer = {
            resource_id for resource_id, revision in
            self._direct_revisions.get(adapter, {}).items()
            if revision > scan_started_generation
        }
        for resource_id in newer:
            validated.pop(resource_id, None)
        delete_ids.difference_update(newer)

    def _drop_foreign_resources(
        self, adapter: str, validated: dict[str, dict[str, Any]], delete_ids: set[str],
        resource_errors: list[dict[str, Any]],
    ) -> None:
        """Leave out upserts and deletes of records another adapter owns (the lock is held)."""
        for resource_id in tuple(validated):
            existing = self._records.get(resource_id)
            owner = stripped_text((existing or {}).get("source", {}).get("adapter"))
            if existing and owner != adapter:
                validated.pop(resource_id)
                resource_errors.append(
                    {
                        "resource_id": resource_id,
                        "error": (
                            f"resource id is already owned by adapter {owner}"
                        ),
                    }
                )
        for resource_id in tuple(delete_ids):
            existing = self._records.get(resource_id)
            owner = stripped_text((existing or {}).get("source", {}).get("adapter"))
            if existing and owner != adapter:
                delete_ids.discard(resource_id)
                resource_errors.append(
                    {
                        "resource_id": resource_id,
                        "error": (
                            f"adapter {adapter} cannot delete resource owned by {owner}"
                        ),
                    }
                )

    def _replace_records(
        self, validated: dict[str, dict[str, Any]], effective_deletes: set[str], now: str,
    ) -> None:
        """Replace and delete records and their type entries (the lock is held)."""
        for resource_id in effective_deletes | set(validated):
            previous_record = self._records.get(resource_id)
            if previous_record and (resource_id in effective_deletes or
                                    validated[resource_id]["resource_type"] != previous_record["resource_type"]):
                self._type_ids[previous_record["resource_type"]].pop(resource_id, None)
        for resource_id, record in validated.items():
            self._type_ids.setdefault(record["resource_type"], {})[resource_id] = None
        for resource_id in effective_deletes:
            self._records.pop(resource_id, None)
        self._records.update(validated)
        self._index_updated_at = now

    def publish_snapshot(
        self,
        adapter: str,
        records: Iterable[dict[str, Any]],
        source_state: dict[str, Any],
        *,
        persist: bool = True,
        resource_types: set[str] | None = None,
        scan_started_generation: int | None = None,
    ) -> dict[str, Any]:
        # Stored records are replaced, never changed in place: resolving the
        # adapter's source paths works on a snapshot outside the lock.
        with self._lock:
            previous_ids = set(self._adapter_ids.get(adapter) or set())
            if resource_types is not None:
                previous_ids = {rid for rid in previous_ids
                                if self._records[rid]["resource_type"] in resource_types}
            current_records = list(self._records.items())
        records_by_other_adapters = {
            resource_id: record
            for resource_id, record in current_records
            if stripped_text((record.get("source") or {}).get("adapter")) != adapter
        }
        # Only an error without an ID needs the records by source path, and
        # resolving every source path costs one system call per component.
        previous_by_path: dict[str, set[str]] | None = None

        def previous_ids_for_path(error_path: str) -> set[str]:
            nonlocal previous_by_path
            if previous_by_path is None:
                previous_by_path = {}
                for resource_id, record in current_records:
                    raw_path = stripped_text((record.get("source") or {}).get("path"))
                    if resource_id in previous_ids and raw_path:
                        previous_by_path.setdefault(
                            _resolved_source_path(raw_path), set()
                        ).add(resource_id)
            return previous_by_path.get(_resolved_source_path(error_path), set())

        incoming_by_id: dict[str, dict[str, Any]] = {}
        rejected_ids: set[str] = set()
        protected_ids: set[str] = set()
        resource_errors = [
            dict(item)
            for item in source_state.get("resource_errors") or []
            if isinstance(item, dict)
        ]
        for error in resource_errors:
            resource_id = stripped_text(error.get("resource_id"))
            error_path = stripped_text(error.get("path"))
            if not resource_id and error_path:
                matched_ids = previous_ids_for_path(error_path)
                protected_ids.update(matched_ids)
                if len(matched_ids) == 1:
                    error["resource_id"] = next(iter(matched_ids))
            if resource_id in previous_ids:
                protected_ids.add(resource_id)
        for raw in records:
            raw_id = stripped_text(raw.get("resource_id")) if isinstance(raw, dict) else ""
            try:
                record = _validate_record(raw, adapter)
                resource_id = record["resource_id"]
                if resource_types is not None and record["resource_type"] not in resource_types:
                    raise ValueError(f"record outside refreshed resource types: {resource_id}")
                if resource_id in incoming_by_id or resource_id in rejected_ids:
                    incoming_by_id.pop(resource_id, None)
                    rejected_ids.add(resource_id)
                    if resource_id in previous_ids:
                        protected_ids.add(resource_id)
                    raise ValueError(
                        f"adapter {adapter} produced duplicate id {resource_id}"
                    )
                owner = stripped_text(
                    (records_by_other_adapters.get(resource_id) or {})
                    .get("source", {})
                    .get("adapter")
                )
                if owner:
                    raise ValueError(
                        f"resource id {resource_id} is already owned by adapter {owner}"
                    )
                incoming_by_id[resource_id] = record
            except Exception as exc:
                if raw_id in previous_ids:
                    protected_ids.add(raw_id)
                resource_errors.append(
                    {
                        "resource_id": raw_id,
                        "error": str(exc)[:1000],
                    }
                )
        incoming_ids = set(incoming_by_id) | protected_ids
        next_source_state = {
            **source_state,
            "resource_error_count": len(resource_errors),
        }
        if resource_errors:
            next_source_state["resource_errors"] = resource_errors[:100]
        else:
            next_source_state.pop("resource_errors", None)
        if protected_ids:
            next_source_state["preserved_resource_ids"] = sorted(protected_ids)[:100]
        else:
            next_source_state.pop("preserved_resource_ids", None)
        with self._lock:
            deletes = tuple(sorted(previous_ids - incoming_ids))
            changed = tuple(
                record
                for resource_id, record in incoming_by_id.items()
                if self._records.get(resource_id) != record
            )
            initial_publish = adapter not in self._adapter_status
        return self.apply(
            ChangeSet(
                adapter=adapter,
                upserts=changed,
                deletes=deletes,
                source_state={
                    **next_source_state,
                    "initial_publish": initial_publish,
                },
            ),
            persist=persist,
            scan_started_generation=scan_started_generation,
        )

    def generation(self) -> int:
        with self._lock:
            return self._change_generation

    def mark_checked(
        self,
        adapter: str,
        source_state: dict[str, Any],
        *,
        persist: bool = True,
    ) -> None:
        now = utc_now_iso()
        observed = time.monotonic()
        with self._lock:
            previous = self._adapter_status.get(adapter) or {}
            self._adapter_status[adapter] = {
                **previous,
                "last_checked_at": now,
                "last_error": "",
                "resource_count": len(self._adapter_ids.get(adapter) or set()),
                "source_state": _json_value(source_state),
            }
            # Only scan cursors/timestamps may be coalesced. Fingerprints,
            # errors and other adapter facts still commit immediately.
            semantic = {key: value for key, value in source_state.items()
                        if key not in {"checked_at", "sources_since"}}
            checkpoint = self._checkpoints.get(adapter)
            if (checkpoint is not None and observed - checkpoint[0] < 60.0
                    and checkpoint[1] == semantic and not previous.get("last_error")
                    and adapter not in self._dirty_adapters):
                return
            self._checkpoints[adapter] = (observed, _json_value(semantic))
            self._mark_adapters_dirty(upserts=(adapter,))
            self._change_generation += 1
        if persist:
            self._persist()

    def mark_error(
        self,
        adapter: str,
        error: BaseException,
        *,
        persist: bool = True,
    ) -> None:
        now = utc_now_iso()
        with self._lock:
            previous = self._adapter_status.get(adapter) or {}
            self._adapter_status[adapter] = {
                **previous,
                "last_checked_at": now,
                "last_error": str(error)[:1000],
                "resource_count": len(self._adapter_ids.get(adapter) or set()),
            }
            self._mark_adapters_dirty(upserts=(adapter,))
            self._change_generation += 1
        if persist:
            self._persist()


    def type_counts(self) -> dict[str, int]:
        with self._lock:
            return {kind: len(ids) for kind, ids in self._type_ids.items()}

    def query(
        self,
        *,
        actor: str = "",
        q: str = "",
        resource_types: Iterable[str] = (),
        facets: Iterable[str] = (),
        projects: Iterable[str] = (),
        statuses: Iterable[str] = (),
        attribute_filters: dict[str, Iterable[str]] | None = None,
        limit: int = 50,
        offset: int = 0,
        include_attributes: bool = False,
        records_projector: ResourceRecordsProjector | None = None,
        records_projector_types: frozenset[str] | None = None,
        paper_rows: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if paper_rows is not None:
            if set(resource_types) != {"paper"} or q or facets or projects or statuses or attribute_filters:
                raise ValueError("paper_rows requires an unranked paper-only query")
            return self._query_paper_rows(actor=actor, options=paper_rows, limit=limit, offset=offset)
        enabled_types = self.resource_types.enabled_types()
        query = ResourceQuery.from_kwargs(
            {
                "actor": actor,
                "q": q,
                "resource_types": resource_types,
                "facets": facets,
                "projects": projects,
                "statuses": statuses,
                "attribute_filters": attribute_filters,
                "limit": limit,
                "offset": offset,
                "include_attributes": include_attributes,
            }
        )
        with timing.timed_request() as timer:
            scores: dict[int, float] = {}
            records, updated_at, mark = self._query_candidates(
                query, timer, enabled_types=enabled_types,
                records_projector=records_projector, records_projector_types=records_projector_types,
            )
            records, mark = self._visible_query_batch(
                records, query, timer, mark, records_projector, records_projector_types, scores=scores,
            )
            result = query_records(
                records,
                query,
                index_updated_at=updated_at,
                _filtered_scores=scores,
            )
            mark = timer.add("rank_and_copy", mark)
            self._with_current_capabilities(result["resources"], actor)
            self._set_current_urls(result["resources"], records)
            timer.add("canonical_urls", mark)
            timer.report_if_slow(
                "query", SLOW_QUERY_SECONDS,
                candidates=len(records), returned=len(result.get("resources") or []),
                facets=sorted(query.facets), resource_types=sorted(query.resource_types),
            )
        return result

    def _query_paper_rows(self, *, actor: str, options: dict[str, Any], limit: int, offset: int) -> dict[str, Any]:
        """Bounded persisted Paper reads; authorize before counting the visible offset.

        Keyword queries use the stored exact substring projection.
        """
        from management_portal.society_service import business_fact_views

        if options.get("catalog_changes") is True and set(options) <= {"catalog_changes", "cursor"}:
            from management_portal.resources.resource_index_paper_changes import page
            return page(self, actor, options.get("cursor"))
        if set(options) == {"registration_keys"}:
            return self._paper_registrations(actor, options["registration_keys"])
        if set(options) - {"year", "analysis", "ids", "keyword"}:
            raise ValueError("unsupported paper row filter")
        if "paper" not in self.resource_types.enabled_types():
            return {"resources": []}
        limit, offset = max(1, min(int(limit), 500)), max(0, int(offset))
        document = "record_json"
        clauses = [f"{document}->>'resource_type' = 'paper'"]
        parameters: list[Any] = []
        if options.get("year"):
            clauses.append(f"COALESCE({document}->'attributes'->>'year', '') = ANY(%s)")
            parameters.append(str(options["year"]).split(","))
        if options.get("analysis") in {"ready", "missing"}:
            clauses.append(f"COALESCE({document}->'attributes'->>'has_analysis', 'false') = %s")
            parameters.append("true" if options["analysis"] == "ready" else "false")
        if "ids" in options:
            identifiers = list(dict.fromkeys(str(value) for value in options["ids"]))
            if not identifiers:
                return {"resources": []}
            clauses.append("resource_id = ANY(%s)")
            parameters.append(identifiers)
        keyword = str(options.get("keyword") or "").strip().casefold()
        if keyword:
            text = f"{document}->>'_paper_keyword_text'"
            clauses.append(f"strpos(({text}), %s) > 0")
            parameters.append(keyword.replace("\x00", "\ufffd"))
        sql = (
            f"SELECT {document} - %s::text[] AS record_json"
            " FROM resource_index_records WHERE " + " AND ".join(clauses)
        )
        sql += f" ORDER BY COALESCE({document}->'attributes'->>'year', '') COLLATE \"C\" DESC, "
        sql += f"COALESCE({document}->'attributes'->>'venue', '') COLLATE \"C\" DESC, "
        sql += f"COALESCE({document}->>'title', '') COLLATE \"C\" DESC, resource_id DESC LIMIT %s OFFSET %s"
        result: list[dict[str, Any]] = []
        consumed = visible = 0
        batch_size = limit
        with self.database.snapshot() as connection:
            while len(result) < limit:
                rows = connection.execute(sql, (list(INDEX_ONLY_FIELDS), *parameters, batch_size, consumed)).fetchall()
                if not rows:
                    break
                records = business_fact_views.live_resources(located_record(row["record_json"]) for row in rows)
                if keyword:
                    records = self._filter_private_records(records, actor)
                for record, readable in zip(records, readable_flags(records, actor)):
                    if not readable:
                        continue
                    if visible >= offset:
                        result.append(record)
                        if len(result) == limit:
                            break
                    visible += 1
                consumed += len(rows)
                if len(rows) < batch_size:
                    break
        return {"resources": result}

    def _paper_registrations(self, actor: str, keys: list[dict]) -> dict[str, Any]:
        """Align one catalog with authorized IDs. No discovery rows cross the RPC."""
        from management_common.feature_contributions import contribution
        from management_portal.society_service import business_fact_views

        if not isinstance(keys, list) or not all(isinstance(key, dict) for key in keys):
            raise ValueError("registration_keys requires a list of paper keys")
        if not keys or "paper" not in self.resource_types.enabled_types():
            return {"registrations": [""] * len(keys)}
        match = contribution("resource.paper_registration_candidates")
        if match is None:
            raise ValueError("Paper registration matching is unavailable")

        # As in ordinary discovery, pin replaced-only records under the index
        # lock. Pass the Paper owner only detached matching fields, never the
        # source, abstract, keyword corpus or the full mutable attributes.
        with self._lock:
            snapshot = {rid: self._records[rid] for rid in self._type_ids.get("paper", ())}

        def fields():
            for rid, record in snapshot.items():
                attributes = record.get("attributes") or {}
                identifiers = record.get("_paper_identifiers") or attributes.get("identifiers")
                yield {
                    "id": rid, "title": record["title"],
                    "identifiers": dict(identifiers) if isinstance(identifiers, dict) else {},
                    **{name: attributes[name] for name in ("slug", "pdf_path", "analysis_path") if name in attributes},
                }

        ranked = match(keys, fields())
        candidates = {rid for group in ranked for rid in group if rid in snapshot}
        allowed = set()
        ids = list(candidates)
        for start in range(0, len(ids), 500):
            batch = [{"resource_id": rid, "resource_type": "paper"} for rid in ids[start:start + 500]]
            live = self._filter_private_records(business_fact_views.live_resources(batch), actor)
            allowed.update(row["resource_id"] for row, ok in zip(live, readable_flags(live, actor)) if ok)
        return {"registrations": [next((rid for rid in group if rid in allowed), "") for group in ranked]}

    def project_changes(
        self,
        projects: Iterable[str],
        *,
        actor: str = "",
        records_projector: ResourceRecordsProjector | None = None,
        records_projector_types: frozenset[str] | None = None,
        projector_preserves_modified_at: bool = False,
    ) -> dict[str, str]:
        """Latest visible source timestamp per Project, with fresh ownership and access."""
        query = ResourceQuery.from_kwargs({"actor": actor, "projects": projects})
        changed: dict[str, str] = {}
        if not query.projects:
            return changed
        with timing.timed_request() as timer:
            candidates, _, mark = self._query_candidates(
                query, timer, enabled_types=self.resource_types.enabled_types(),
                records_projector=records_projector, records_projector_types=records_projector_types,
            )
            requested_count = len(query.projects)
            scanned = 0
            for batch, upper_bound in _project_change_batches(
                candidates, projector_preserves_time=records_projector is None or projector_preserves_modified_at,
            ):
                mark = timer.add("order_candidates", mark)
                if upper_bound is not None:
                    # Equal timestamps cannot improve a maximum. An empty time
                    # never contributes, even to a project with no result yet.
                    pending = frozenset(p for p in query.projects if changed.get(p, "") < upper_bound)
                    if not pending:
                        break
                    if pending != query.projects:
                        query = replace(query, projects=pending)
                scanned += len(batch)
                records, mark = self._visible_query_batch(
                    batch, query, timer, mark, records_projector, records_projector_types,
                )
                if not records:
                    continue
                for record, readable in zip(records, readable_flags(records, query.actor)):
                    if not readable:
                        continue
                    moment = _source_moment(record)
                    for project in (record.get("attributes") or {}).get("project_ids") or ():
                        project = str(project)
                        if project in query.projects and moment > changed.get(project, ""):
                            changed[project] = moment
                mark = timer.add("readable_changes", mark)
            timer.report_if_slow("project_changes", SLOW_QUERY_SECONDS,
                                 candidates=len(candidates), scanned=scanned, projects=requested_count)
        return changed

    def _query_candidates(
        self,
        query: ResourceQuery,
        timer: Any,
        *,
        enabled_types: Iterable[str],
        records_projector: ResourceRecordsProjector | None,
        records_projector_types: frozenset[str] | None,
    ) -> tuple[list[dict[str, Any]], str, float]:
        """Capture one index snapshot and prune only by fields stable under projection."""
        mark = timer.started
        with self._lock:
            if query.resource_types:
                records = [self._records[resource_id]
                           for resource_type in query.resource_types
                           for resource_id in self._type_ids.get(resource_type, ())]
            else:
                records = list(self._records.values())
            updated_at = self._index_updated_at
        mark = timer.add("snapshot", mark)
        records = [record for record in records if record['resource_type'] in enabled_types]
        records = prefilter_query_candidates(records, query)
        from management_portal.society_service import business_fact_views
        if query.projects:
            # Dynamic collaboration ownership must be projected first. All
            # other types retain their indexed project membership, so avoid
            # decorating unrelated resources before the late full filter.
            dynamic = set(business_fact_views.PROJECTED_RESOURCE_TYPES)
            if records_projector_types is None and records_projector is not None:
                dynamic.update(record["resource_type"] for record in records)
            else:
                dynamic.update(records_projector_types or ())
            records = [record for record in records
                       if record["resource_type"] in dynamic or query.projects.intersection(
                           str(project) for project in (record.get("attributes") or {}).get("project_ids") or ())]
        return records, updated_at, timer.add("prefilter", mark)

    def _visible_query_batch(
        self,
        records: list[dict[str, Any]],
        query: ResourceQuery,
        timer: timing.StepTimer,
        mark: float,
        records_projector: ResourceRecordsProjector | None,
        records_projector_types: frozenset[str] | None,
        *,
        scores: dict[int, float] | None = None,
    ) -> tuple[list[dict[str, Any]], float]:
        """Read live facts before applying project, lifecycle and personal AMA filters."""
        if records_projector is not None and (
            records_projector_types is None or
            any(record["resource_type"] in records_projector_types for record in records)
        ):
            records = records_projector(records)
        mark = timer.add("descriptors", mark)
        from management_portal.society_service import business_fact_views

        if any(row["resource_type"] in business_fact_views.PROJECTED_RESOURCE_TYPES for row in records):
            records = self._project_business_facts(records)
        else:
            records = business_fact_views.live_resources(records)
        mark = timer.add("business_facts", mark)
        records = filter_query_candidates(records, query, scores=scores)
        mark = timer.add("filter", mark)
        records = self._filter_private_records(records, actor=query.actor)
        mark = timer.add("private_visibility", mark)
        return records, mark

    def suggest(
        self,
        *,
        actor: str = "",
        q: str = "",
        limit: int = 30,
        resource_type: str = "",
        records_projector: ResourceRecordsProjector | None = None,
        excluded_types: Iterable[str] = (),
    ) -> dict[str, Any]:
        enabled_types = self.resource_types.enabled_types() - frozenset(excluded_types)
        query = ResourceQuery.from_kwargs({
            "actor": actor, "q": q, "limit": limit,
            "resource_types": [resource_type] if resource_type else [],
        })
        if not query.q:
            return {"resources": []}
        with self._lock:
            if query.resource_types:
                records = [self._records[resource_id]
                           for resource_type in query.resource_types
                           for resource_id in self._type_ids.get(resource_type, ())]
            else:
                records = list(self._records.values())
        ranked = [
            (score, record)
            for record in records
            if record.get('resource_type') in enabled_types
            if not query.resource_types or record.get("resource_type") in query.resource_types
            if (score := score_id_title(record, query.q)) > 0
        ]
        ranked.sort(key=lambda row: (
            -row[0],
            stripped_text(row[1].get("resource_type")),
            stripped_text(row[1].get("title")).casefold(),
            stripped_text(row[1].get("resource_id")),
        ))
        visible: list[dict[str, Any]] = []
        batch_size = query.limit
        access_query = ResourceQuery(actor=query.actor, limit=batch_size)
        for start in range(0, len(ranked), batch_size):
            batch = ranked[start:start + batch_size]
            records = [record for _score_value, record in batch]
            if records_projector is not None:
                records = records_projector(records)
            records = self._project_business_facts(records)
            scores: dict[int, float] = {}
            records = filter_query_candidates(records, access_query, scores=scores)
            if not records:
                continue
            records = self._filter_private_records(records, actor)
            projected = query_records(
                records,
                access_query,
                _filtered_scores=scores,
            )
            self._set_current_urls(projected["resources"], records)
            by_id = {item["resource_id"]: item
                     for item in self._with_current_capabilities(projected["resources"], actor)}
            for score, record in batch:
                item = by_id.get(record["resource_id"])
                if item is None:
                    continue
                item["score"] = round(score, 3)
                visible.append(item)
                if len(visible) == query.limit:
                    return {"resources": visible}
        return {"resources": visible}

    def get(self, resource_id: str, *, actor: str = "") -> dict[str, Any]:
        clean_id = stripped_text(resource_id)
        with self._lock:
            record = self._records.get(clean_id)
            record = _json_value(record) if record else None
        item = self._record_with_current_facts(record, actor) if record else None
        visible = self._apply_record_access([item], actor) if item else []
        if not visible or not visible[0]["capabilities"]["read"]:
            raise KeyError(clean_id)
        item.pop("search_terms", None)
        for field in INDEX_ONLY_FIELDS:
            item.pop(field, None)
        return item

    @staticmethod
    def readonly_authorization_snapshot() -> dict[str, Any]:
        """Read persisted authorization facts without constructing an index.

        No adapters, worker, schema initialization or ownership upgrade runs.
        The database owner supplies an independent read-only transaction.
        """
        database = portal_database(schema=resource_database_schema())
        with database.readonly_snapshot() as connection:
            updated = connection.execute(
                "SELECT max(content_changed_at) AS value FROM resource_index_adapters").fetchone()
            records = []
            for row in connection.execute(
                'SELECT resource_id, adapter, record_json FROM resource_index_records ORDER BY resource_id'
            ).fetchall():
                record = _validate_record(located_record(row['record_json']), str(row['adapter']))
                if record['resource_id'] != row['resource_id']:
                    raise RuntimeError('Resource index row identity does not match its record')
                records.append(record)
        return IndexStore._authorization_projection(str(updated['value'] or '') if updated else '', records)

    @staticmethod
    def _authorization_projection(revision, records) -> dict[str, Any]:
        return {"revision": revision, "records": [
                {"resource_id": record["resource_id"], "resource_type": record["resource_type"],
                 "title": record.get("title", ""), "attributes": _json_value(record.get("attributes") or {})}
                for record in records
            ]}

    def authorization_snapshot(self) -> dict[str, Any]:
        # Record values are replaced, never mutated in place. Capture their
        # references and the matching revision atomically; detach attributes
        # after releasing the shared index lock.
        with self._lock:
            revision = self._index_updated_at
            records = tuple(self._records.values())
        return self._authorization_projection(revision, records)

    @staticmethod
    def _set_current_urls(items: list[dict[str, Any]], records: Iterable[dict[str, Any]]) -> None:
        """Returned rows carry the Portal surface current code gives them; a cached url may be stale."""
        wanted = {item["resource_id"] for item in items}
        sources = {record["resource_id"]: record for record in records if record["resource_id"] in wanted}
        for item in items:
            current_url = portal_url_for_resource(
                item["resource_id"], item["resource_type"], record=sources[item["resource_id"]],
            )
            if current_url:
                item["url"] = current_url

    @staticmethod
    def _record_for_read(record: dict[str, Any]) -> dict[str, Any]:
        item = _json_value(record)
        current_url = portal_url_for_resource(
            item.get("resource_id"), item.get("resource_type"), record=item,
        )
        if current_url:
            item["url"] = current_url
        return item

    def _project_business_facts(
        self,
        records: Iterable[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Every query uses fresh lifecycle and Family facts, even with a custom projector.

        Unrelated candidates remain readonly views; only the returned page is
        deeply copied. Lifecycle reads are batched and never assemble graphs,
        execution settings or Resident workspaces for discovery.
        """
        from management_portal.society_service.business_fact_views import project_resources as domain_facts
        return domain_facts(list(records))

    def _apply_record_access(
        self,
        rows: list[dict[str, Any]],
        actor: str,
    ) -> list[dict[str, Any]]:
        return self._with_current_capabilities(self._filter_private_records(rows, actor), actor)

    def _filter_private_records(
        self,
        rows: list[dict[str, Any]],
        actor: str,
    ) -> list[dict[str, Any]]:
        from management_portal.society_service.lineage.access_policy import hidden_private_ids

        hidden = hidden_private_ids(actor, rows)
        return [item for item in rows if item.get("resource_id") not in hidden]

    def _with_current_capabilities(self, items: list[dict[str, Any]], actor: str) -> list[dict[str, Any]]:
        """A request-time view; business facts and stored descriptors stay unchanged.

        The whole page is decided in one permission batch. A decision per item
        reads the scheme's snapshot once per resource: ListProjects reads every
        resource of every Project and took 10 to 60 seconds that way.
        """
        for item, allowed in zip(items, readable_flags(items, actor)):
            item["capabilities"] = {name: allowed for name in ("discover", "read", "manage")}
        return items

    def _record_with_current_facts(
        self,
        record: dict[str, Any],
        actor: str,
    ) -> dict[str, Any] | None:
        item = self._record_for_read(record)
        from management_portal.society_service import business_fact_views
        if item.get("resource_type") in business_fact_views.PROJECTED_RESOURCE_TYPES:
            return next(iter(business_fact_views.project_resources([item])), None)
        return item

    def internal_get(self, resource_id: str) -> dict[str, Any]:
        with self._lock:
            record = self._records.get(stripped_text(resource_id))
            if not record:
                raise KeyError(resource_id)
            return _json_value(record)

    def status(self, running: Iterable[str] = (), pending: Iterable[str] = ()) -> dict[str, Any]:
        with self._lock:
            return {
                "schema": SCHEMA,
                "index_updated_at": self._index_updated_at,
                "resource_count": len(self._records),
                "running_adapters": sorted(set(running)),
                "pending_adapters": sorted(set(pending)),
                "adapters": _json_value(self._adapter_status),
            }
