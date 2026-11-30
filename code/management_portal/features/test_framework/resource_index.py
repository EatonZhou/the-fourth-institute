"""Test-owned resource index adapter; loaded only by the Test feature hook (``resource.index_adapters``)."""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from management_common.site.config import portal_project_ids
from management_common.test_source_paths import case_data_root, tests_root
from management_portal.resources.resource_index_adapters import _PathsAdapter
from management_portal.resources.resource_index_records import _timestamp_iso, resource_record
from management_portal.features.test_framework.catalog import ROOT
from management_portal.features.test_framework.catalog_source import catalog_paths

# Snapshot the loaded projection; later disk edits take effect after reload.
PROJECTION_CODE_FINGERPRINT = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


class TestCatalogAdapter(_PathsAdapter):
    name = "test"
    resource_types = frozenset({"test"})

    def __init__(self) -> None:
        # The catalog is built from the test sources (catalog_source).
        self.cases_root = case_data_root(ROOT)
        self.roots = (tests_root(ROOT),)

    def source_paths(self) -> list[Path]:
        return catalog_paths(ROOT)

    def scan(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        from management_portal.features.test_framework.resource_provider import catalog_repository

        records: list[dict[str, Any]] = []
        project_ids = portal_project_ids()
        cases, resource_errors = catalog_repository().projection()
        modified: dict[Path, str] = {}

        def source_of(item: dict[str, Any]) -> Path:
            implementations = item["implementations"]
            return ROOT / implementations[0]["source"] if implementations else self.cases_root

        for case in cases:
            item = case.public()
            path = source_of(item)
            if path not in modified:
                try:
                    modified[path] = _timestamp_iso(path.stat().st_mtime)
                except OSError:
                    modified[path] = ""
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
        return records, {
            "test_count": len(records),
            "resource_errors": resource_errors,
        }


ADAPTERS = (TestCatalogAdapter,)
