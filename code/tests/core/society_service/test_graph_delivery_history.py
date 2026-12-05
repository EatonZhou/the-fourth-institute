"""Deletion cleanup for pending wire deliveries."""

from management_portal.society_service import state_store
from management_portal.society_service.graph import graph_storage, paths, retirement
from management_portal.society_service.lineage import program_wire_queue
from tests.support.lineage_program_runtime_claims_test_support import _event, lineage_id

WIRE = "wire_expired"


def pending(lid):
    event = _event(42)
    program_wire_queue.defer_event_for_wire(
        lid, "event_source_pending", WIRE, "cursor-42", event, policy="queue"
    )
    path = event["payload"]["trigger_path_id"]
    paths.event_settled(path, "event_source_pending", event["id"])
    return path


def test_deleted_wire_recovery_preserves_live_unknown_delivery(lineage_id):
    path = pending(lineage_id)
    retirement.retire_deleted_backlog(lineage_id, {"wires": [{"id": WIRE}]})
    assert paths.get(lineage_id, path)["status"] == "active"
    database = state_store.get_lineage_data_store().database
    with database.transaction() as c:
        c.execute(
            "INSERT INTO lineage_nodes(node_id,lineage_id,node_type) VALUES('source',%s,'event_source')",
            (lineage_id,),
        )
        c.execute(
            "INSERT INTO lineage_edges(edge_id,lineage_id,edge_type,source_node_id,target_node_id) "
            "VALUES(%s,%s,'route','source','source')",
            (WIRE, lineage_id),
        )
        graph_storage.delete_missing(
            c, lineage_id, {WIRE}, set(), "2026-12-04T00:00:00Z", actor="sample_admin"
        )
    assert paths.get(lineage_id, path)["status"] == "cancelled"
    assert program_wire_queue.pending_wire_deliveries(lineage_id, WIRE) == []
