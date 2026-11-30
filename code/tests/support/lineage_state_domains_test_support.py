"""Shared test fixtures for lineage state domains."""

from __future__ import annotations
from tests.support.society_service_test_support import install_resource_boundary
from pathlib import Path
import pytest
from management_portal.society_service.lineage import lifecycle as lineage_lifecycle
from management_portal.society_service.lineage import aggregate as lineage_aggregate
from tests.support.instance_test_support import lineage_folders


ACTOR = "sample_admin"


FIRST = "resident_111111111111"


SECOND = "resident_222222222222"


@pytest.fixture()
def lineage_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    root = tmp_path / "lineages"
    monkeypatch.setattr(lineage_aggregate, "DATA_ROOT", root)
    lineage_folders(monkeypatch, root / "lineages")
    install_resource_boundary(monkeypatch)
    return root


def _create() -> dict:
    return lineage_lifecycle.create_lineage(
        {
            "title": "State domains",
            "project_id": "project_test",
            "nodes": [
                {
                    "id": FIRST,
                    "title": "First",
                    "x": 10,
                    "y": 20,
                },
                {
                    "id": SECOND,
                    "title": "Second",
                    "x": 30,
                    "y": 40,
                },
            ],
            "edges": [],
            "program": {
                "components": [
                    {
                        "id": "event_source_manual_a",
                        "kind": "event_source",
                        "config": {
                            "event_type": "manual.triggered",
                        },
                        "x": 50,
                        "y": 60,
                    }
                ],
                "wires": [],
            },
        },
        ACTOR,
    )
