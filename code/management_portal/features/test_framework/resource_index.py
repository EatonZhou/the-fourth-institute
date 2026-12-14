"""Test-owned resource index adapter; loaded only by the Test feature hook (``resource.index_adapters``)."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from management_common.canonical_json import canonical_json_digest
from management_common.scan_cancellation import check_scan_cancelled
from management_common.site.config import portal_project_ids
from management_common.test_source_paths import case_data_root, tests_root
from management_portal.resources.resource_index_adapters import _PathsAdapter
from management_portal.resources.resource_index_records import ChangeSet, _timestamp_iso, resource_record
from management_portal.features.test_framework.catalog import ROOT
from management_portal.features.test_framework.catalog_source import catalog_paths, catalog_revision, source_revision
from management_portal.features.test_framework.models import CatalogError, TestCase


@dataclass(frozen=True)
class _Projection:
    fingerprint: str
    projects: list[str]
    cases: dict[str, tuple[TestCase, str]]


def _fingerprint(revision, projects, extras) -> str:
    return canonical_json_digest((revision, projects, extras), ensure_ascii=True)


def _matches(state, revision, projects) -> bool:
    extras = catalog_revision([Path(path) for path in state.get("additional_paths", ())])
    return _fingerprint(revision, projects, extras) == state.get("fingerprint")


class TestCatalogAdapter(_PathsAdapter):
    name = "test"
    projection_version = "1"
    resource_types = frozenset({"test"})

    def __init__(self) -> None:
        from management_portal.features.test_framework.resource_provider import catalog_repository

        self._repository = catalog_repository()
        self._previous: _Projection | None = None
        self.cases_root = case_data_root(ROOT)
        self.roots = (tests_root(ROOT),)

    def source_paths(self) -> list[Path]:
        return catalog_paths(ROOT)

    def fingerprint(self) -> str:
        return _fingerprint(catalog_revision(self.source_paths()), portal_project_ids(), ())

    def source_scope(self) -> dict[str, Any]:
        # The change finder checks indexed implementation paths for removals.
        # Discovery itself belongs to the catalog: pins, Live and explicit JSON
        # can affect unrelated files, including files with no indexed case.
        return {}

    def reconcile_source_changes(self, previous_state):
        revision = catalog_revision(self.source_paths())
        if not _matches(previous_state, revision, portal_project_ids()):
            return [str(self.roots[0])], {}
        return [], {}

    def scan(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        projects = portal_project_ids()
        records, _, state = self._project(projects)
        for error in state["resource_errors"]:
            source = error["resource_id"]
            if source in {"explicit", "catalog"}:
                # A broken declaration file or pin map has no safe per-ID delta.
                raise CatalogError(error["error"])
            if source.endswith(".py"):
                # Let the snapshot owner protect every previous case in this file.
                error["path"] = str(ROOT / source)
                error["resource_id"] = ""
        return records, state

    def scan_changes(self, paths, previous, previous_state) -> ChangeSet | None:
        # Only diff against the inputs of a published, error-free snapshot.
        # A restart, failed publication, or ambiguous catalog requires the
        # full owner validation and protection rules.
        if (not previous_state.get("fingerprint") or previous_state.get("resource_error_count")
                or len(previous) != previous_state.get("test_count")):
            return None
        projects = portal_project_ids()
        revision = catalog_revision(self.source_paths())
        if _matches(previous_state, revision, projects):
            return ChangeSet(self.name)
        cached = self._previous
        if not cached or cached.fingerprint != previous_state["fingerprint"] or cached.projects != projects:
            return None
        records, deletes, state = self._project(projects, cached.cases)
        if state["resource_errors"]:
            return None
        return ChangeSet(self.name, tuple(records), deletes, state)

    def _project(self, project_ids, previous=None):
        records: list[dict[str, Any]] = []
        revision, cases, resource_errors = self._repository.index_projection()
        modified: dict[Path, str] = {}
        current = {}
        sources = dict(revision)
        extras = {}
        paths: dict[str, Path] = {}
        for case in cases:
            check_scan_cancelled()
            item = case.public()
            implementations = item["implementations"]
            source = implementations[0]["source"] if implementations else ""
            if source not in paths:
                paths[source] = ROOT / source if source else self.cases_root
            path = paths[source]
            if path not in modified:
                key = str(path)
                if key in sources:
                    stamp = sources[key]
                else:
                    stamp = extras[key] = source_revision(path)
                modified[path] = _timestamp_iso(stamp.mtime_ns / 1_000_000_000) if stamp else ""
            current[case.id] = (case, modified[path])
            if previous is not None and previous.get(case.id) == current[case.id]:
                continue
            try:
                records.append(
                    resource_record(
                        resource_id=case.id,
                        resource_type="test",
                        title=item["title"],
                        summary=item["description"],
                        adapter=self.name,
                        path=path,
                        modified_at=modified[path],
                        facets=["test", *item["aspects"]],
                        attributes={
                            "project_ids": list(project_ids),
                            "read_scope": "global",
                            "status": item["lifecycle"],
                            "key": item["key"],
                            "module": item["module"],
                            "module_path": item["module_path"],
                            "importance": item["importance"],
                            "aspects": item["aspects"],
                            "is_design_point": item["is_design_point"],
                            "design_refs": item["design_refs"],
                            "design_point_ref": item.get("design_point_ref") or "",
                            "implementation_count": len(item["implementations"]),
                        },
                        search_terms=[
                            item["key"],
                            item["module"],
                            *item["design_refs"],
                            item.get("design_point_ref") or "",
                        ],
                    )
                )
            except Exception as exc:
                resource_errors.append(
                    {
                        "resource_id": case.id,
                        "path": str(path),
                        "error": str(exc)[:1000],
                    }
                )
        # Explicit cases may refer to a separate implementation or the cases
        # directory. Both contribute the indexed source modification time.
        fingerprint = _fingerprint(revision, project_ids, sorted(extras.items()))
        # Retain the comparison inputs, never a caller's mutable record. An
        # uncommitted candidate cannot match a different published fingerprint.
        self._previous = None if resource_errors else _Projection(fingerprint, project_ids, current)
        deletes = tuple(sorted(previous.keys() - current.keys())) if previous else ()
        return records, deletes, {
            "fingerprint": fingerprint,
            "additional_paths": sorted(extras),
            "test_count": len(current) if previous is not None else len(records),
            "resource_errors": resource_errors,
        }


ADAPTERS = (TestCatalogAdapter,)
