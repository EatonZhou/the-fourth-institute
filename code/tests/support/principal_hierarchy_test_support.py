"""Shared test fixtures for principal hierarchy."""

from __future__ import annotations
from management_portal.society_service.resident import catalog as resident_catalog
import copy
from management_portal.society_service.lineage import lifecycle as lineage_lifecycle, reads as lineage_reads, resident_nodes as lineage_resident_nodes, state as lineage_state
from management_portal.society_service import invariant_locks, principal_hierarchy as hierarchy
from management_portal.society_service.lineage import aggregate as lineage_aggregate
from tests.support.resident_creation_test_support import _new_session_payload


def family(title):
    graph = lineage_lifecycle.create_lineage({"title": title, "project_id": "project_test"}, "sample_admin")
    root = lineage_resident_nodes.create_lineage_resident(graph["lineage_id"], _new_session_payload(title), "sample_admin")["resident"]
    graph = lineage_reads.get_lineage(graph["lineage_id"], "sample_admin")
    if graph["leader_resident_id"] != root["resident_id"]:
        lineage_lifecycle.update_lineage_metadata(graph["lineage_id"], {"leader_resident_id": root["resident_id"], "expected_revision": graph["revision"]}, "sample_admin")
    return root


def make_project_graph(lineage_id, project_id="project_test"):
    """Store an existing Lineage as its Project's principal graph.

    Production creates the Project Lineage with its Project (CreateProject); a
    scenario that needs members and child Lineages first writes the same scope
    through the Lineage state transaction, where the store keeps one principal
    graph per Project.
    """
    with invariant_locks.catalog_lock("principal-hierarchy", operation="test"), lineage_aggregate.lineage_scope(lineage_id):
        current = lineage_aggregate.read_lineage(lineage_id, actor="sample_admin")
        candidate = copy.deepcopy(current)
        candidate[hierarchy.FIELD] = hierarchy.lineage_scope(
            {"level": "project", "scope_id": project_id}, project_id=current["project_id"],
        )
        resident_catalog.get_catalog().state_store.transaction(
            lambda: lineage_state._persist_lineage_state_transaction(current, candidate, "principal_hierarchy"),
        )
