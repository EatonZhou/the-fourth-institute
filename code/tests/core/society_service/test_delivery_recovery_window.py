"""Exercise the writer-window upgrade and repeatable reservation recovery."""
import psycopg
from management_common.portal.database import portal_database_url
from management_portal.society_service.state_store import get_lineage_data_store
from management_portal.society_service.graph import delivery_budget
from tests.support.lineage_program_runtime_claims_test_support import lineage_id




def test_old_reservation_preserves_failed_receipt(lineage_id):
    from tests.support.canonical_domain_fixture import canonical_projection
    from management_portal.execution.agent_data.data_store import get_agent_data_store
    from management_portal.execution.agent_data.data_tables import initialize_agent_data
    with get_agent_data_store().database.install_schema() as c:
        initialize_agent_data(c)
    rid = "resident_83c43fe38c41"
    wire = "wire_000000000017"
    canonical_projection(rid, lineage_id=lineage_id)
    database = get_lineage_data_store().database
    with database.transaction() as c:
        c.execute("""INSERT INTO lineage_edges(edge_id,lineage_id,edge_type,source_node_id,target_node_id)
                  VALUES(%s,%s,'route',%s,%s)""", (wire,lineage_id,rid,rid))
    delivery_budget.reserve(lineage_id, wire, "lost", 1)
    delivery_budget.reconcile(lineage_id)
    assert delivery_budget.reserve(lineage_id, wire, "other", 1)["status"] == "limited"
    with database.transaction() as c:
        c.execute("UPDATE wire_delivery_receipts SET reserved_at=now()-interval '25 hours' WHERE message_id='lost'")
    delivery_budget.reconcile(lineage_id)
    lost = delivery_budget.reserve(lineage_id, wire, "lost", 1)
    assert lost["status"] == "failed" and lost["failure_reason"]
    other = delivery_budget.reserve(lineage_id, wire, "other", 1)
    assert other["status"] == "reserved"
    with database.transaction() as c:
        c.execute("UPDATE wire_delivery_receipts SET reserved_at=now()-interval '25 hours' WHERE message_id='other'")
        c.execute("""INSERT INTO instruction_executions(instruction_id,instruction,scope_kind,scope_id,caller,entry,
                  request_key,fingerprint,status,created_at,updated_at,references_json,error_json)
                  VALUES(%s,'DeliverMessage','lineage',%s,'creator','lineage','lineage-delivery:other','fingerprint',
                         'failed',now(),now(),'{}','{"commit_state":"committed"}')""", (other["instruction_id"], lineage_id))
    delivery_budget.reconcile(lineage_id)
    assert delivery_budget.reserve(lineage_id, wire, "other", 1)["status"] == "reserved"


def test_audit_finds_finished_checkpoint_on_active_path(lineage_id):
    from scripts.portal_architecture_database import work_queries
    database = get_lineage_data_store().database
    checks = work_queries()
    with database.transaction() as c:
        c.execute("""INSERT INTO trigger_paths(trigger_path_id,lineage_id,root_kind,occurrence_id,root_node_id,
                    cause_kind,cause_id,occurred_at,input_json,status)
                    VALUES('path-test',%s,'event','occ-test','source','external','cause',now(),'{}','active')""",
                  (lineage_id,))
        c.execute("""INSERT INTO trigger_path_work VALUES('path-test',%s,
                  '{"dispatch_done":true,"deliveries":{},"steps":{"step":{"status":"completed"}}}')""", (lineage_id,))
        assert c.execute(checks["society.closed_checkpoints_on_active_paths"]).fetchone()[0] == 1
        assert c.execute(checks["society.overdue_wire_reservations"]).fetchone()[0] == 0
