"""Shared fixtures and builders for isa lineage lifecycle."""

from __future__ import annotations

import pytest
from management_portal.society_service import project_folders
from tests.support.isa_test_support import ok, reset_kernels
from tests.support.resident_creation_test_support import future_creation_store  # noqa: F401 - fixture


@pytest.fixture
def lineage(future_creation_store, monkeypatch):  # noqa: F811 - pytest fixture
    monkeypatch.setattr(project_folders, "project_root_for_id", lambda _: future_creation_store)
    reset_kernels()
    created = ok("CreateLineage", {"title": "Team", "project_id": "project_test"}, key="lineage")
    yield created["lineage_id"]
    reset_kernels()


def resident(lineage_id: str, title: str) -> str:
    return ok("CreateResident", {"lineage_id": lineage_id, "title": title, "provider": "codex"}, key=f"r-{title}")["resident_id"]


def graph(lineage_id: str) -> dict:
    return ok("GetLineage", {"lineage_id": lineage_id})["lineage"]
