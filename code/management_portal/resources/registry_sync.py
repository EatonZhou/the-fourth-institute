"""Keep a resource registry collection in step with what a scan finds on disk.

A scan reports groups: each group lists the on-disk locations (Git
checkouts, manuscript roots) that make up one logical resource.  A
``RegistrySync`` declaration names the match keys a stored record is known
by and the keys one scanned location looks up.  ``sync`` gives each group
the ID of the stored record it shares a key with (or a new ID), lets the
caller merge the group into that record, and writes the records that
changed.
"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Hashable, Iterable

from management_common.instance.locations import located_path, stored_location
from management_portal.resources import get_resource_service
from management_portal.resources.registry_store import announce_registry_changes, get_registry_store


Record = dict[str, Any]


def resolved_path(value: object) -> str:
    return str(Path(str(value or "").strip()).resolve(strict=False))


def merge_locations(stored: Iterable[object], current: Iterable[Record]) -> list[Record]:
    """The scanned locations over the stored ones, sorted by path.

    A location is identified by its resolved ``path``; a scanned location
    keeps the stored fields it does not set itself.  A stored location the
    scan no longer finds stays in the record with ``present`` refreshed, so
    a moved or unmounted directory does not lose its resource ID.
    """
    previous = {
        resolved_path(item.get("path")): dict(item)
        for item in stored
        if isinstance(item, dict) and item.get("path")
    }
    merged: dict[str, Record] = {}
    for item in current:
        path = resolved_path(item["path"])
        merged[path] = {**previous.get(path, {}), **item, "path": path}
    for path, item in previous.items():
        if path not in merged:
            merged[path] = {**item, "present": Path(path).is_dir()}
    return sorted(merged.values(), key=lambda item: str(item.get("path") or "").strip().casefold())


@dataclass(frozen=True)
class RegistrySync:
    resource_type: str
    collection: str
    # What one scanned location is called in error messages.
    location: str
    record_keys: Callable[[Record], Iterable[Hashable]]
    location_keys: Callable[[Record], Iterable[Hashable]]
    # Directory fields: stored as area references inside an area, else as
    # canonical absolute paths; callers always see absolute paths.
    path_fields: tuple[str, ...] = ()
    locations_field: str = ""
    location_path_fields: tuple[str, ...] = ()

    def _convert(self, record: Record, convert: Callable[[str], str]) -> Record:
        result = dict(record)
        for field in self.path_fields:
            if isinstance(result.get(field), str) and result[field]:
                result[field] = convert(result[field])
        if self.locations_field and isinstance(result.get(self.locations_field), list):
            locations = []
            for item in result[self.locations_field]:
                if isinstance(item, dict):
                    item = dict(item)
                    for field in self.location_path_fields:
                        if isinstance(item.get(field), str) and item[field]:
                            item[field] = convert(item[field])
                locations.append(item)
            result[self.locations_field] = locations
        return result

    def stored(self, record: Record) -> Record:
        """The storage form of a record about to be written."""
        return self._convert(record, stored_location)

    def validated(self, document_id: str, record: object) -> Record:
        if not isinstance(record, dict):
            raise ValueError(f"{self.resource_type} registry document must be an object: {document_id}")
        record_id = str(record.get("id") or "").strip()
        if not get_resource_service().is_valid_id(record_id, self.resource_type):
            raise ValueError(f"invalid {self.resource_type} id in registry: {record_id!r}")
        if record_id != document_id:
            raise ValueError(f"registry id mismatch: {document_id}")
        return self._convert(record, located_path)

    def records(self, source: Any = None) -> dict[str, Record]:
        """Every stored record by ID, read from ``source`` (a registry writer) or the store."""
        documents = (get_registry_store() if source is None else source).documents(self.collection)
        return {key: self.validated(key, value) for key, value in documents.items()}

    @contextmanager
    def _indexed_records(self, apply):
        # Preparing scan keys may inspect many filesystem locations. Take the
        # directory decision lock only after that work and validate the owner
        # revision under the same collection lock used by every registry writer.
        from management_portal.resources.directory.registrations import directory_writer
        store = get_registry_store()
        def indexed(source=None):
            records = self.records(source)
            index = {}
            for resource_id, record in records.items():
                for key in self.record_keys(record):
                    index.setdefault(key, set()).add(resource_id)
            return records, index

        revision = store.revision(self.collection) if apply else None
        records, index = indexed()
        if not apply:
            yield None, records, index
            return
        with directory_writer(self.collection, 'auto_registration_ignore') as writer:
            if store.revision(self.collection) != revision:
                records, index = indexed(writer)
            yield writer, records, index

    def sync(
        self,
        groups: list[list[Record]],
        *,
        merge: Callable[[Record | None, str, list[Record]], Record],
        apply: bool,
        forced_id: str = "",
        scanning: bool = False,
    ) -> dict[str, Any]:
        """Match, merge and (with ``apply``) write every group.

        ``merge(stored, record_id, group)`` returns the record for a group;
        ``stored`` is ``None`` for a new record.  ``forced_id`` attaches a
        single group to an existing record whatever its keys say, unless the
        group already belongs to another record.
        """
        kind = self.resource_type
        service = get_resource_service()
        if forced_id and not service.is_valid_id(forced_id, kind):
            raise ValueError(f"invalid {kind} id: {forced_id}")
        if forced_id and len(groups) != 1:
            raise ValueError(f"an explicit {kind} id can only register one {self.location}")
        changes: dict[str, str] = {}
        store = get_registry_store()
        from management_common.directory.cleanup_store import get_directory_cleanup_store
        queue = get_directory_cleanup_store()
        source = self._indexed_records(apply) if groups else nullcontext((None, {}, {}))
        with source as (writer, stored, index):
            if forced_id and forced_id not in stored:
                raise KeyError(f"{kind} id is not registered: {forced_id}")
            created: list[Record] = []
            updated: list[Record] = []
            unchanged: list[str] = []
            if scanning and groups:
                keys = {item["path"]: self.collection + ":" + resolved_path(item["path"])
                        for group in groups for item in group}
                ignores = (writer or store).get_many("auto_registration_ignore", keys.values())
            for group in groups:
                if scanning:
                    group = [item for item in group if keys[item['path']] not in ignores
                             and not queue.pending_at(item['path'], connection=writer.connection if writer else None)]
                    if not group:
                        continue
                if writer is not None:
                    for item in group:
                        queue.assert_available(item['path'], connection=writer.connection)
                        # Cleanup may have finished while registration waited for the path lock.
                        if kind == "repo" and not Path(item["path"]).is_dir():
                            raise FileNotFoundError(f"Repo directory not found: {item['path']}")
                matches = {
                    record_id
                    for item in group
                    for key in self.location_keys(item)
                    for record_id in index.get(key, ())
                }
                if len(matches) > 1:
                    paths = ", ".join(item["path"] for item in group)
                    raise ValueError(f"{self.location} group matches multiple {kind} ids {sorted(matches)}: {paths}")
                if forced_id and matches and matches != {forced_id}:
                    raise ValueError(
                        f"{self.location} already belongs to {sorted(matches)}; cannot attach it to {forced_id}"
                    )
                record_id = forced_id or next(iter(matches), "") or service.new_id(kind, stored.keys())
                existing = stored.get(record_id)
                merged = merge(existing, record_id, group)
                if existing is None:
                    created.append(merged)
                    change = "created"
                elif _without_timestamp(existing) != _without_timestamp(merged):
                    updated.append(merged)
                    change = "updated"
                else:
                    unchanged.append(record_id)
                    continue
                # A later group of the same scan merges into this result.
                stored[record_id] = merged
                if writer is not None:
                    writer.put(self.collection, record_id, self.stored(merged))
                    changes.setdefault(record_id, change)
        announce_registry_changes(self.collection, changes, resource_type=kind)
        return {
            "applied": apply,
            f"logical_{kind}_count": len(groups),
            "created_count": len(created),
            "updated_count": len(updated),
            "unchanged_count": len(unchanged),
            "created": created,
            "updated": updated,
            "unchanged": sorted(unchanged),
        }


def _without_timestamp(record: Record) -> Record:
    return {key: value for key, value in record.items() if key != "updated_at"}
