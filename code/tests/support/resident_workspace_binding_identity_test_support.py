"""Shared test fixtures for resident workspace binding identity."""

import pytest
from tests.support.resident_creation_test_support import future_creation_store as resident_creation_store
from tests.support.instance_test_support import lineage_folders


@pytest.fixture
def future_creation_store(resident_creation_store, monkeypatch):
    # Storage and the Lineage host resolve the same canonical layout in v30.
    lineage_folders(monkeypatch, resident_creation_store / "lineages")
    return resident_creation_store
