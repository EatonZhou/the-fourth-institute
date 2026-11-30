"""Shared test fixtures for hatg projection receipts."""

from __future__ import annotations
from tests.support.runtime_configuration_support import configure_runtime
import socket
import subprocess
import pytest
from management_portal.hatg import routing
from management_portal.society_service import invariant_locks; from management_portal.society_service.lineage import lifecycle as lineage_lifecycle
from management_portal.society_service.lineage import aggregate as lineage_aggregate
from tests.support.society_service_test_support import install_resource_boundary
from tests.support.isa_test_support import isolated_instruction_store, run  # noqa: F401 - fixture


@pytest.fixture
def projection_fixture(isolated_instruction_store, isolate_portal_databases, tmp_path, monkeypatch):
    configure_runtime(component='society' if str('0') == '1' else '')
    monkeypatch.setattr(invariant_locks, "_ROOT_PROVIDER", lambda: tmp_path / "locks")

    def reject(*args, **kwargs):
        raise AssertionError("projection regression prohibits external effects")

    monkeypatch.setattr(socket.socket, "connect", reject)
    monkeypatch.setattr(subprocess, "Popen", reject)
    records = install_resource_boundary(monkeypatch)
    created = lineage_lifecycle.create_lineage({"title": "projection fixture", "nodes": [], "edges": []}, "sample_admin")
    before = lineage_aggregate.read_lineage_state(created["lineage_id"])
    request = {
        "lineage_id": created["lineage_id"],
        "idempotency_key": "projection-fixture",
        "description": "committed fixture",
    }
    return before, request, records


def submit(request, actor="sample_admin"):
    """UpdateLineage through the ISA; the result is returned, not raised."""

    return run("UpdateLineage", {"lineage_id": request["lineage_id"], "changes": {"description": request["description"]}},
               actor=actor, key=request["idempotency_key"])


def execution_record(instruction_id):
    return routing.kernel_for("lineage", required=True).store.get(instruction_id)
