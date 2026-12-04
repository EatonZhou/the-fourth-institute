"""Resource index adapters for registry and database records: Projects, collaboration
descriptors, the resource registry, devices, saved searches and Workbenches."""
from __future__ import annotations

from management_common.feature_contributions import contributions

from management_common.canonical_json import canonical_json, canonical_json_digest
import hashlib
import json
import logging
from pathlib import Path
from typing import Any, Iterable

from management_common.portal.database import portal_database
from management_common.database.time import iso_time
from management_common.text_values import stripped_text
from management_portal.resources import project_registry, semantic_search_store
from management_portal.resources.providers import project as project_provider
from management_portal.resources.schema import resource_relation
from management_portal.resources.registry_store import get_registry_store, parse_registry_change_key
from management_portal.resources.collaboration_registry import (
    descriptor_resource_record,
    CollaborationDescriptorStore,
)

from ...resources import device_identity_backend, resource_identity_backend, search_identity_backend

from management_portal.resources.resource_index_adapters import (
    LEGACY_CORE_FINGERPRINT, _adapter_projection_code_fingerprint, _PathsAdapter,
    legacy_projection_fingerprint,
)
from management_portal.resources.resource_index_records import RESOURCE_IDENTITY, _timestamp_iso, _json_value, resource_record, ChangeSet


LOGGER = logging.getLogger(__name__)


class ProjectRegistryAdapter(_PathsAdapter):
    name = "project"
    resource_types = frozenset({"project"})
    registry_collections = frozenset({project_registry.COLLECTION})

    def __init__(self) -> None:
        self.roots = ()
        formatters = [providers['project'] for _feature, providers in
                      contributions('resource.index_formatters')
                      if 'project' in providers]
        if len(formatters) > 1:
            raise ValueError('multiple resource index formatters: project')
        self._projector = formatters[0] if formatters else None
        if self._projector is None:
            self.resource_types = frozenset()
            self.registry_collections = frozenset()

    def watch_directories(self) -> list[Path]:
        return []

    def owns_path(self, path: Path) -> bool:
        return False

    @staticmethod
    def change_key(resource_type: str, resource_id: str) -> str:
        from management_portal.resources.registry_store import registry_change_key
        return registry_change_key(project_registry.COLLECTION, resource_id)

    def project_record(self, resource_type: str, item: dict[str, Any]) -> dict[str, Any]:
        if self._projector is None:
            raise ValueError('Project index projection is not installed')
        return self._projector(item)

    def scan_changes(self, paths, previous_records, previous_state) -> ChangeSet:
        del previous_state
        if self._projector is None:
            return ChangeSet(self.name, (), tuple(sorted({record['resource_id'] for record in previous_records})))
        upserts = []
        deletes = []
        changes = {change for change in map(parse_registry_change_key, paths)
                   if change is not None and change[0] == project_registry.COLLECTION}
        if (project_registry.COLLECTION, project_registry.DOCUMENT_ID) in changes:
            current = {
                stripped_text(item.get("id")): self.project_record("project", item)
                for item in project_provider.load_projects_payload().get("projects") or []
                if isinstance(item, dict)
            }
            previous = {record["resource_id"]: record for record in previous_records}
            return ChangeSet(
                self.name,
                tuple(record for resource_id, record in current.items()
                      if previous.get(resource_id) != record),
                tuple(sorted(set(previous) - set(current))),
            )
        for path in paths:
            change = parse_registry_change_key(path)
            if change is None or change[0] != project_registry.COLLECTION:
                continue
            resource_id = change[1]
            try:
                item = project_provider._project_record(resource_id)
            except KeyError:
                deletes.append(resource_id)
            else:
                upserts.append(self.project_record("project", item))
        return ChangeSet(self.name, tuple(upserts), tuple(deletes))

    def scan(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        if self._projector is None:
            return [], {'project_count': 0, 'project_ids': [], 'status_vocab': [],
                        'tag_vocab': [], 'resource_errors': []}
        payload = project_provider.load_projects_payload()
        records = []
        project_ids = []
        resource_errors: list[dict[str, str]] = []
        for item in payload.get("projects") or []:
            if not isinstance(item, dict):
                continue
            project_id = stripped_text(item.get("id"))
            try:
                record = self.project_record("project", item)
            except Exception as exc:
                resource_errors.append(
                    {
                        "resource_id": project_id,
                        "error": str(exc)[:1000],
                    }
                )
                continue
            project_ids.append(project_id)
            records.append(record)
        state = {
            "project_count": len(records),
            "project_ids": project_ids,
            "status_vocab": list(payload.get("status_vocab") or []),
            "tag_vocab": list(payload.get("tag_vocab") or []),
            "resource_errors": resource_errors,
        }
        if "schema_version" in payload:
            state["schema_version"] = payload["schema_version"]
        return records, state


class KnowledgeTagsRegistryAdapter(_PathsAdapter):
    """Projection of the single owner-managed shared configuration."""

    name = "knowledge_tags"
    resource_types = frozenset({"knowledge_tags"})
    registry_collections = frozenset({project_registry.COLLECTION})

    def project_record(self, resource_type: str, item: dict[str, Any]) -> dict[str, Any]:
        if resource_type != "knowledge_tags" or item.get("resource_id") != project_registry.KNOWLEDGE_TAGS_ID:
            raise ValueError("Knowledge tags projection requires the singleton identity")
        current = project_registry.knowledge_tags_configuration()
        return resource_record(
            resource_id=project_registry.KNOWLEDGE_TAGS_ID, resource_type="knowledge_tags",
            title="知识标签", adapter=self.name,
            attributes={"singleton": True, "version": current["version"]},
        )

    def scan(self):
        return [self.project_record("knowledge_tags", {"resource_id": project_registry.KNOWLEDGE_TAGS_ID})], {}

    def scan_changes(self, paths, previous_records, previous_state):
        del previous_records, previous_state
        if not any(change and change[0] == project_registry.COLLECTION
                   for change in map(parse_registry_change_key, paths)):
            return ChangeSet(self.name, (), ())
        records, _ = self.scan()
        return ChangeSet(self.name, tuple(records), ())


class CollaborationRegistryAdapter(_PathsAdapter):
    """Index Resident/Lineage descriptors and the canonical Workspace table."""

    name = "collaboration"
    # Bump only the contract of a type whose projected rows have changed.
    projection_versions = {"resident": "1", "lineage": "1", "workspace": "1", "family": "1"}
    resource_types = frozenset(projection_versions)
    registry_collections = resource_types - {"workspace"}

    def __init__(self) -> None:
        self.roots = ()

    def source_paths(self) -> list[Path]:
        return []

    @staticmethod
    def _workspace_revision():
        from management_portal.resources.workspace.store import get_workspace_store
        store = get_workspace_store()
        with store.database.read() as connection:
            row = connection.execute(f"SELECT count(*) AS n, max(updated_at) AS updated FROM {store.table}").fetchone()
        return {"n": row["n"], "updated": iso_time(row["updated"])}

    def type_fingerprints(self) -> dict[str, str]:
        revisions = get_registry_store().revisions(self.registry_collections)
        sources = {**revisions, "workspace": self._workspace_revision()}
        return {kind: canonical_json_digest([kind, version, sources[kind]])
                for kind, version in self.projection_versions.items()}

    def fingerprint(self) -> str:
        return canonical_json_digest(self.type_fingerprints())

    def legacy_compatible_types(self) -> set[str]:
        return {kind for kind in ("resident", "lineage", "workspace", "family")
                if self.projection_versions.get(kind) == "1"}

    def legacy_fingerprint(self) -> str:
        workspace = canonical_json(self._workspace_revision(), ensure_ascii=True, compact=False)
        return hashlib.sha256((LEGACY_CORE_FINGERPRINT + "\0" +
                               self._registry_fingerprint() + workspace).encode()).hexdigest()

    def watch_directories(self) -> list[Path]:
        return []

    def owns_path(self, path: Path) -> bool:
        return False

    def project_record(self, resource_type: str, item: dict[str, Any]) -> dict[str, Any]:
        # Descriptors are read from the canonical Workspace/Collaboration
        # store so an older RPC result cannot replace newer domain metadata.
        store = CollaborationDescriptorStore()
        current = store.get(item["resource_id"])
        record = self._index_record(current, store)
        if record["resource_type"] != resource_type:
            raise ValueError("collaboration projection type mismatch")
        return record

    def _index_record(
        self,
        item: dict[str, Any],
        store: CollaborationDescriptorStore,
    ) -> dict[str, Any]:
        resource_id = stripped_text(item.get("resource_id"))
        resource_type = RESOURCE_IDENTITY.parse(resource_id).resource_type
        if resource_type not in self.resource_types:
            raise ValueError(
                f"unsupported collaboration resource type: {resource_type}"
            )
        return descriptor_resource_record(item)

    def scan_changes(
        self,
        paths: Iterable[str],
        previous_records: list[dict[str, Any]],
        previous_state: dict[str, Any],
    ) -> ChangeSet:
        store = CollaborationDescriptorStore()
        upserts: dict[str, dict[str, Any]] = {}
        deletes: set[str] = set()
        changed_ids = {
            change[1]
            for change in map(parse_registry_change_key, paths)
            if change is not None and change[0] in self.registry_collections
        }
        for resource_id in sorted(changed_ids):
            try:
                resource_type = RESOURCE_IDENTITY.parse(resource_id).resource_type
            except ValueError:
                continue
            if resource_type not in self.resource_types:
                continue
            try:
                item = store.get(resource_id)
            except KeyError:
                deletes.add(resource_id)
                continue
            upserts[resource_id] = self._index_record(item, store)

        next_types = {
            stripped_text(record.get("resource_id")): stripped_text(record.get("resource_type"))
            for record in previous_records
        }
        for resource_id in deletes:
            next_types.pop(resource_id, None)
        for resource_id, record in upserts.items():
            next_types[resource_id] = stripped_text(record.get("resource_type"))
        counts = {
            resource_type: sum(
                1 for value in next_types.values() if value == resource_type
            )
            for resource_type in sorted(self.resource_types)
        }
        return ChangeSet(
            adapter=self.name,
            upserts=tuple(upserts[key] for key in sorted(upserts)),
            deletes=tuple(sorted(deletes)),
            source_state={
                "counts": counts,
                "last_incremental_path_count": len(changed_ids),
            },
        )

    def scan(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        return self.scan_types(set(self.resource_types))

    def scan_types(self, kinds: set[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        records: list[dict[str, Any]] = []
        counts: dict[str, int] = {}
        resource_errors: list[dict[str, str]] = []
        if self.resource_types.isdisjoint(kinds):
            return records, {"counts": counts, "resource_errors": resource_errors}
        store = CollaborationDescriptorStore()
        for resource_type in self.projection_versions:
            if resource_type not in kinds:
                continue
            count = 0
            for item in store.list(resource_type):
                try:
                    records.append(self._index_record(item, store))
                    count += 1
                except Exception as exc:
                    resource_errors.append(
                        {
                            "resource_type": resource_type,
                            "resource_id": stripped_text(item.get("resource_id")),
                            "error": str(exc)[:1000],
                        }
                    )
            counts[resource_type] = count
        return records, {
            "counts": counts,
            "resource_errors": resource_errors,
        }


class _RepoRegistryProjection:
    projection_version = "1"
    resource_type = "repo"
    collection = resource_identity_backend.REPO_COLLECTION

    def validate(self, resource_id, raw):
        return resource_identity_backend._validated_repo(resource_id, raw)

    def project(self, item, *, adapter):
        resource_id = stripped_text(item.get("resource_id") or item.get("id"))
        projects = [stripped_text(value) for value in item.get("project_ids") or [] if stripped_text(value)]
        checkouts = [value for value in item.get("checkouts") or [] if isinstance(value, dict)]
        remotes = [value for value in item.get("remotes") or [] if isinstance(value, dict)]
        return resource_record(
            resource_id=resource_id, resource_type="repo",
            title=item.get("name") or resource_id, summary=item.get("description"),
            adapter=adapter, modified_at=item.get("updated_at") or item.get("created_at"),
            facets=["repo"],
            attributes={
                "project_ids": projects, "ownership": stripped_text(item.get("ownership")),
                "canonical_checkout": stripped_text(item.get("canonical_checkout")),
                "checkout_paths": [stripped_text(value.get("path")) for value in checkouts if stripped_text(value.get("path"))],
                "status": stripped_text(item.get("status")),
            },
            search_terms=[*projects, item.get("ownership"), item.get("canonical_checkout"),
                          *[stripped_text(value.get("path")) for value in checkouts],
                          *[stripped_text(value.get("url")) for value in remotes]],
        )


class ResourceRegistryAdapter(_PathsAdapter):
    name = "resource_registry"
    _V1_MEMBERS = frozenset({"repo", "tool", "article", "report", "deliverable"})

    def __init__(self) -> None:
        self.roots = ()
        from management_portal.resources.providers.aibackend import AibackendRegistryProjection
        from management_portal.resources.providers.tool import ToolRegistryProjection
        projections = [_RepoRegistryProjection(), ToolRegistryProjection(), AibackendRegistryProjection(), *(
            projection for _feature, projection
            in contributions("resource.registry_projection")
        )]
        self.projections = {source.resource_type: source for source in projections}
        self._collections = {source.collection: source for source in projections}
        if len(self.projections) != len(projections) or len(self._collections) != len(projections):
            raise ValueError("duplicate resource registry projection owner")
        self.resource_types = frozenset(self.projections)
        self.registry_collections = frozenset(self._collections)

    def source_paths(self) -> list[Path]:
        return []

    def type_fingerprints(self) -> dict[str, str]:
        revisions = get_registry_store().revisions(self.registry_collections)
        return {
            source.resource_type: canonical_json_digest([
                source.collection, revisions[source.collection], _adapter_projection_code_fingerprint(source),
            ])
            for source in self.projections.values()
        }

    def fingerprint(self) -> str:
        return canonical_json_digest(self.type_fingerprints())

    def legacy_compatible_types(self) -> set[str]:
        # Each v1 contribution projected its namesake collection, with only
        # resource_type as its identity and an implicit output version of 1.
        return {
            kind for kind, source in self.projections.items()
            if kind in self._V1_MEMBERS and source.collection == kind
            and _adapter_projection_code_fingerprint(source) == canonical_json(
                [kind, [], "1"], ensure_ascii=True, compact=True
            )
        }

    def legacy_fingerprint(self) -> str:
        # A type added after the published v1 snapshots is in none of them: neither its
        # collection nor its projection is part of what a v1 snapshot was built from.
        published = [source for source in self.projections.values() if source.resource_type in self._V1_MEMBERS]
        revisions = get_registry_store().revisions(frozenset(source.collection for source in published))
        digest = hashlib.sha256(
            (LEGACY_CORE_FINGERPRINT + "\0" + canonical_json(revisions, ensure_ascii=True, compact=False)).encode()
        )
        for source in published:
            legacy = legacy_projection_fingerprint(source) or LEGACY_CORE_FINGERPRINT
            digest.update(source.resource_type.encode())
            digest.update(legacy.encode())
        return digest.hexdigest()

    def watch_directories(self) -> list[Path]:
        return []

    def owns_path(self, path: Path) -> bool:
        return False

    def change_key(self, resource_type: str, resource_id: str) -> str:
        from management_portal.resources.registry_store import registry_change_key
        return registry_change_key(self.projections[resource_type].collection, resource_id)

    def project_record(self, resource_type: str, item: dict[str, Any]) -> dict[str, Any]:
        source = self.projections.get(resource_type)
        if source is None:
            raise ValueError(f"unsupported registry resource type: {resource_type}")
        return source.project(item, adapter=self.name)

    def scan_changes(self, paths, previous_records, previous_state) -> ChangeSet:
        del previous_records, previous_state
        registry = get_registry_store()
        upserts = []
        deletes = []
        for path in paths:
            change = parse_registry_change_key(path)
            if change is None or change[0] not in self.registry_collections:
                continue
            collection, resource_id = change
            source = self._collections[collection]
            raw = source.get(resource_id) if hasattr(source, "get") else registry.get(collection, resource_id)
            if raw is None:
                deletes.append(resource_id)
                continue
            source = self._collections[collection]
            item = source.validate(resource_id, raw)
            upserts.append(self.project_record(source.resource_type, item))
        return ChangeSet(self.name, tuple(upserts), tuple(deletes))

    def scan(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        return self.scan_types(set(self.resource_types))

    def scan_types(self, kinds: set[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        records: list[dict[str, Any]] = []
        resource_errors: list[dict[str, str]] = []
        state: dict[str, Any] = {"resource_errors": resource_errors}
        for source in self.projections.values():
            if source.resource_type not in kinds:
                continue
            items = []
            documents = (source.documents() if hasattr(source, "documents")
                         else get_registry_store().documents(source.collection))
            for resource_id, document in documents.items():
                try:
                    items.append(source.validate(resource_id, document))
                except Exception as exc:
                    resource_errors.append({"resource_type": source.resource_type, "resource_id": resource_id,
                                            "error": str(exc)[:1000]})
            state[source.resource_type + "_count"] = len(items)
            for item in items:
                try:
                    records.append(self.project_record(source.resource_type, item))
                except Exception as exc:
                    resource_errors.append({"resource_type": source.resource_type,
                                            "resource_id": stripped_text(item.get("id") or item.get("resource_id")),
                                            "error": str(exc)[:1000]})
        return records, state


class DeviceRegistryAdapter(_PathsAdapter):
    name = "device"
    resource_types = frozenset({"device"})
    registry_collections = frozenset({device_identity_backend.DEVICE_COLLECTION})
    # Device observations are a cache file written by the GPU monitor.
    roots = (device_identity_backend.DEFAULT_STATUS_PATH,)

    def _registry_fingerprint(self):
        from management_portal.resources import device_store
        return str(device_store.revision())

    _GPU_OBSERVATION_FIELDS = (
        "state",
        "busy",
        "gpu_util_percent",
        "memory_supported",
        "memory_total_mb",
        "memory_used_mb",
        "memory_free_mb",
        "memory_util_percent",
        "unified_memory_total_mb",
        "unified_memory_used_mb",
        "unified_memory_used_percent",
        "temperature_c",
        "power_draw_w",
        "power_limit_w",
        "compute_processes",
        "graphics_processes",
    )
    _SERVER_OBSERVATION_FIELDS = (
        "gpu_count",
        "available_gpu_count",
        "busy_gpu_count",
        "empty_gpu_count",
        "idle_gpu_count",
        "busy_gpu_indexes",
        "stale",
        "refresh_error",
        "error",
    )

    @staticmethod
    def _observed_fields(
        observation: dict[str, Any],
        names: Iterable[str],
    ) -> dict[str, Any]:
        return {
            name: _json_value(observation[name])
            for name in names
            if name in observation
        }

    @staticmethod
    def change_key(resource_type: str, resource_id: str) -> str:
        from management_portal.resources.registry_store import registry_change_key
        return registry_change_key(device_identity_backend.DEVICE_COLLECTION, resource_id)

    def project_record(
        self, resource_type: str, device: dict[str, Any],
        *, observation: dict[str, Any] | None = None,
        child_ids: Iterable[str] = (),
    ) -> dict[str, Any]:
        device_id = stripped_text(device.get("resource_id") or device.get("device_id"))
        device_kind = stripped_text(device.get("device_kind"))
        network = device.get("network") if isinstance(device.get("network"), dict) else {}
        access_methods = device.get("access_methods") if isinstance(device.get("access_methods"), dict) else {}
        monitor = device.get("monitor") if isinstance(device.get("monitor"), dict) else {}
        observation = observation or {}
        observed_at = stripped_text(observation.get("updated_at"))
        parent_id = stripped_text(device.get("parent_device_id"))
        dynamic = self._observed_fields(
            observation,
            self._GPU_OBSERVATION_FIELDS if device_kind == "gpu" else self._SERVER_OBSERVATION_FIELDS,
        )
        runtime_status = stripped_text(observation.get("state") if device_kind == "gpu" else observation.get("status"))
        attributes = {
            "status": runtime_status or stripped_text(device.get("lifecycle")),
            "created_at": stripped_text(device.get("created_at")),
            "updated_at": observed_at or stripped_text(device.get("updated_at")),
            "relations": [resource_relation("parent", parent_id)] if parent_id else [],
            "device_kind": device_kind, "lifecycle": stripped_text(device.get("lifecycle")),
            "hostname": stripped_text(device.get("hostname")), "location": stripped_text(device.get("location")),
            "ip": stripped_text(network.get("primary_ip")),
            "mac_addresses": list(network.get("mac_addresses") or []),
            "access_methods": _json_value(access_methods),
            "parent_device_id": parent_id, "gpu_device_ids": sorted(child_ids),
            "expected_gpu_count": int(monitor.get("expected_gpu_count") or 0),
            "gpu_index": device.get("gpu_index"), "gpu_uuid": stripped_text(device.get("gpu_uuid")),
            "model": stripped_text(device.get("model")), "observed_at": observed_at,
            **dynamic,
        }
        if device_kind == "gpu_server":
            summary_parts = ["GPU server", stripped_text(device.get("hostname")), stripped_text(network.get("primary_ip"))]
        elif device_kind == "gpu":
            summary_parts = ["GPU", stripped_text(device.get("model"))]
        else:
            summary_parts = [stripped_text(device.get("description")), stripped_text(device.get("model")),
                             stripped_text(device.get("hostname")), stripped_text(network.get("primary_ip"))]
        return resource_record(
            resource_id=device_id, resource_type="device",
            title=stripped_text(device.get("name")) or device_id,
            summary=" · ".join(value for value in summary_parts if value),
            adapter=self.name, modified_at=observed_at or device.get("updated_at"),
            facets=["device", device_kind], attributes=attributes,
            search_terms=[device_kind, device.get("hostname"), network.get("primary_ip"),
                          *(network.get("mac_addresses") or []), device.get("gpu_uuid"),
                          device.get("model"), parent_id],
        )

    def scan_changes(self, paths, previous_records, previous_state) -> ChangeSet:
        del previous_state
        from management_portal.resources import device_store
        changed_ids = {
            change[1] for change in map(parse_registry_change_key, paths)
            if change is not None and change[0] == device_identity_backend.DEVICE_COLLECTION
        }
        if not changed_ids:
            return ChangeSet(self.name)
        try:
            observations = device_identity_backend.load_device_observations(self.roots[0])
        except Exception:
            # A full scan records this in its resource errors; a registry change
            # projects the devices without their observations and says so here.
            LOGGER.warning("device observations unreadable at %s; projecting registry fields only",
                           self.roots[0], exc_info=True)
            observations = {}
        children: dict[str, set[str]] = {}
        affected_parents = {
            stripped_text((record.get("attributes") or {}).get("parent_device_id"))
            for record in previous_records
            if stripped_text(record.get("resource_id")) in changed_ids
        }
        for record in previous_records:
            parent_id = stripped_text((record.get("attributes") or {}).get("parent_device_id"))
            if parent_id and stripped_text(record.get("resource_id")) not in changed_ids:
                children.setdefault(parent_id, set()).add(stripped_text(record.get("resource_id")))
        upserts = []
        deletes = []
        for resource_id in sorted(changed_ids):
            raw = device_store.get(resource_id)
            if raw is None:
                deletes.append(resource_id)
                continue
            device = device_identity_backend._normalize_record(raw, resource_id)
            parent_id = stripped_text(device.get("parent_device_id"))
            if parent_id:
                affected_parents.add(parent_id)
                children.setdefault(parent_id, set()).add(resource_id)
            upserts.append(self.project_record("device", device,
                observation=observations.get(resource_id), child_ids=children.get(resource_id, ())))
        for parent_id in sorted(affected_parents - changed_ids - {""}):
            raw = device_store.get(parent_id)
            if raw is not None:
                parent = device_identity_backend._normalize_record(raw, parent_id)
                upserts.append(self.project_record("device", parent,
                    observation=observations.get(parent_id), child_ids=children.get(parent_id, ())))
        return ChangeSet(self.name, tuple(upserts), tuple(deletes))

    def scan(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        devices, resource_errors = device_identity_backend.scan_device_records()
        try:
            observations = device_identity_backend.load_device_observations(
                self.roots[0]
            )
        except Exception as exc:
            observations = {}
            resource_errors.append(
                {
                    "path": str(self.roots[0]),
                    "error": str(exc)[:1000],
                }
            )
        child_ids: dict[str, list[str]] = {}
        for device in devices:
            parent_id = stripped_text(device.get("parent_device_id"))
            if parent_id:
                child_ids.setdefault(parent_id, []).append(stripped_text(device.get("device_id")))

        records: list[dict[str, Any]] = []
        counts: dict[str, int] = {}
        for device in devices:
            device_id = stripped_text(device.get("device_id"))
            try:
                device_kind = stripped_text(device.get("device_kind"))
                counts[device_kind] = counts.get(device_kind, 0) + 1
                records.append(
                    self.project_record(
                        "device", device, observation=observations.get(device_id),
                        child_ids=child_ids.get(device_id) or (),
                    )
                )
            except Exception as exc:
                resource_errors.append(
                    {
                        "resource_id": device_id,
                        "error": str(exc)[:1000],
                    }
                )
        return records, {
            "counts": counts,
            "observation_count": len(observations),
            "status_path": str(self.roots[0]),
            "resource_errors": resource_errors,
        }


class MailboxTodoAdapter(_PathsAdapter):
    """Discovery cache only; the owner rechecks private reads and supplies ordering."""

    name = "mailbox_todo"
    resource_types = frozenset({"mailbox_todo"})

    def fingerprint(self):
        from management_portal.resources import mailbox_todos
        rows = mailbox_todos.all_items()
        return canonical_json_digest(rows, ensure_ascii=True, compact=False)

    def project_record(self, resource_type, item):
        from management_portal.resources import mailbox_todos
        if resource_type != "mailbox_todo":
            raise ValueError("Mailbox Todo projection requires its resource type")
        current = mailbox_todos.lookup_resource(item["resource_id"])
        return self._project_body(current)

    def _project_body(self, current):
        result = resource_record(
            resource_id=current["resource_id"], resource_type="mailbox_todo",
            title=current["text"], adapter=self.name, modified_at=current["updated_at"],
            attributes=current,
        )
        result["version"] = current["version"]
        return result

    def scan(self):
        from management_portal.resources import mailbox_todos
        rows = mailbox_todos.all_items()
        return [self._project_body(row) for row in rows], {}


class SavedSearchAdapter(_PathsAdapter):
    name = "saved_search"
    resource_types = frozenset({"search"})
    def fingerprint(self) -> str:
        return LEGACY_CORE_FINGERPRINT + ':' + semantic_search_store.fingerprint()

    def scan(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        records = []
        source_records, resource_errors = (
            search_identity_backend.scan_search_resources()
        )
        for item in source_records:
            search_id = stripped_text(item.get("id"))
            surface = stripped_text(item.get("surface"))
            project_id = stripped_text(item.get("project"))
            try:
                records.append(resource_record(
                    resource_id=search_id,
                    resource_type="search",
                    title=item.get("query") or search_id,
                    summary=f"{surface.title()} semantic search · {int(item.get('result_count') or 0)} results",
                    adapter=self.name,
                    modified_at=_timestamp_iso(item.get("updated_at") or item.get("created_at")),
                    facets=["search", surface],
                    attributes={
                        "surface": surface,
                        "resource_scope": stripped_text(item.get("resource_scope")),
                        "project_ids": [project_id] if project_id else [],
                        "search_kind": stripped_text(item.get("search_kind")),
                        "status": stripped_text(item.get("status")),
                        "result_count": int(item.get("result_count") or 0),
                        "created_by": stripped_text(item.get("created_by")),
                    },
                    search_terms=[surface, item.get("search_kind"), item.get("status")],
                ))
            except Exception as exc:
                resource_errors.append(
                    {
                        "resource_id": search_id,
                        "error": str(exc)[:1000],
                    }
                )
        return records, {
            "search_count": len(records),
            "resource_errors": resource_errors,
        }


class WorkbenchAdapter(_PathsAdapter):
    name = "workbench"
    resource_types = frozenset({"workbench"})

    def __init__(self) -> None:
        self.roots = ()

    def source_paths(self) -> list[Path]:
        return []

    def fingerprint(self) -> str:
        store = portal_database(schema="workbenches")
        digest = hashlib.sha256(LEGACY_CORE_FINGERPRINT.encode("ascii"))
        with store.read_transaction() as connection:
            if connection.execute("SELECT to_regclass('apps')").fetchone()[0] is None:
                return digest.hexdigest()
            for row in connection.execute(
                "SELECT id, revision, published, updated_at FROM apps ORDER BY id"
            ):
                digest.update(json.dumps(
                    (row["id"], row["revision"], row["published"], iso_time(row["updated_at"])),
                    ensure_ascii=False, separators=(",", ":"),
                ).encode())
                digest.update(b"\n")
        return digest.hexdigest()

    def project_record(self, resource_type: str, app: dict[str, Any]) -> dict[str, Any]:
        return resource_record(
            resource_id=app.get("resource_id") or app["workbench_id"],
            resource_type="workbench", title=app["title"],
            summary=app.get("description", ""), adapter=self.name,
            modified_at=app.get("updated_at", ""), facets=["workbench"],
            attributes={
                "created_by": app["created_by"], "project_ids": app.get("project_ids", []),
                "bindings": app["bindings"],
            },
        )

    def scan(self):
        store = portal_database(schema="workbenches")
        with store.read() as connection:
            if connection.execute("SELECT to_regclass('apps')").fetchone()[0] is None:
                return [], {"workbench_count": 0}
            from ..tables import manifest
            apps = [manifest(connection, row) for row in connection.execute("SELECT * FROM apps").fetchall()]
        records = [self.project_record("workbench", app) for app in apps]
        return records, {"workbench_count": len(records)}
