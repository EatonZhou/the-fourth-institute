"""Shared test fixtures for lineage batch deletion."""

from __future__ import annotations
from tests.support import lineage_graph_changes as graph_changes
import pytest
from management_portal.society_service.lineage import resident_nodes as lineage_resident_nodes; from management_portal.society_service.resident import catalog as resident_catalog
from tests.support.isa_test_support import reset_kernels
from tests.support.lineage_member_projection_test_support import _family
from tests.support.resident_creation_test_support import future_creation_store, _new_session_payload  # noqa: F401


@pytest.fixture
def deletion_set(future_creation_store):
    lineage_id, leader_id, first_id = _family()
    second_id = lineage_resident_nodes.create_lineage_resident(
        lineage_id, _new_session_payload("Second member"), "sample_admin",
    )["resident"]["resident_id"]
    component = graph_changes.create_component(
        lineage_id, {"kind": "event_source", "title": "Batch event", "config": {}}, "sample_admin",
    )["component"]
    store = resident_catalog.get_catalog().state_store
    reset_kernels()
    yield lineage_id, leader_id, [first_id, second_id], component["id"], store
    reset_kernels()
