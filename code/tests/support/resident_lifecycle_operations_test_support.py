"""Shared test fixtures for resident lifecycle operations."""

from __future__ import annotations
import pytest
from management_portal.society_service import invariant_locks
from management_portal.society_service.resident.lifecycle import ResidentLifecycleOperations
from management_portal.society_service.state_store import LineageDataStore


@pytest.fixture
def operations(tmp_path, monkeypatch):
    monkeypatch.setattr(invariant_locks, "_ROOT_PROVIDER", lambda: tmp_path)
    return ResidentLifecycleOperations(LineageDataStore())
