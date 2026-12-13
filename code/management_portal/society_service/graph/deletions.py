"""Retire a graph identity and all dependent connections in the writer's transaction."""
from collections import defaultdict
from contextlib import contextmanager

from management_common.state import deletions
from management_portal.hatg.kernel import current_instruction_id
from management_portal.resources.directory.registrations import record_removal


@contextmanager
def deletion_scope(conn):
    scope = deletions.current_operation()
    if scope:
        yield
        return
    cause = current_instruction_id()
    if not cause:
        cause = conn.execute("SELECT 'society-delete:'||pg_current_xact_id()::text AS cause").fetchone()["cause"]
    with deletions.operation("SocietyService", cause):
        yield


def remove_graph_objects(conn, lineage_id, selected, *, actor, at, include_residents=False):
    from management_common.state import reads
    from .edge_storage import WIRE_TYPES
    from ..domain_ports import graph_retirement_port

    ids = sorted(set(selected))
    if not ids:
        return
    nodes = conn.execute("""SELECT n.node_id,n.node_type,coalesce(c.title,b.title,'') AS title,l.project_id
        FROM lineage_nodes n JOIN lineages l USING(lineage_id)
        LEFT JOIN lineage_components c USING(node_id) LEFT JOIN function_blocks b ON b.function_block_id=n.node_id
        WHERE n.lineage_id=%s AND n.node_id=ANY(%s) AND (n.node_type<>'resident' OR %s)
        ORDER BY n.node_id FOR UPDATE OF n""", (lineage_id, ids, include_residents)).fetchall()
    node_ids = [n["node_id"] for n in nodes]
    edges = conn.execute("""WITH RECURSIVE affected(edge_id) AS (
        SELECT edge_id FROM lineage_edges WHERE (lineage_id=%s AND edge_id=ANY(%s))
           OR source_node_id=ANY(%s) OR target_node_id=ANY(%s)
        UNION SELECT e.edge_id FROM affected a JOIN lineage_edges e ON e.target_edge_id=a.edge_id)
        SELECT e.edge_id,e.lineage_id,e.edge_type,e.label,l.project_id FROM affected a
        JOIN lineage_edges e USING(edge_id) JOIN lineages l USING(lineage_id)
        ORDER BY e.edge_id FOR UPDATE OF e""", (lineage_id, ids, node_ids, node_ids)).fetchall()
    wires = defaultdict(list)
    with deletion_scope(conn):
        for item in nodes:
            kind = item["node_type"]
            if kind == "resident":
                # Its identity and directory were retired by the Resident owner.
                if not deletions.get(conn, kind, item["node_id"]):
                    raise ValueError("Resident graph removal requires a committed deletion decision")
                continue
            if kind == "blackboard":
                reads.forget_conversation(conn, "board:" + item["node_id"])
            record_removal(conn, kind if kind in ("function_block", "blackboard") else "node", item["node_id"],
                           actor=actor, parent_id=lineage_id, title=item["title"], project_id=item["project_id"] or "", deleted_at=at)
        for edge in edges:
            record_removal(conn, "edge", edge["edge_id"], actor=actor, parent_id=edge["lineage_id"],
                           title=edge["label"] or "", project_id=edge["project_id"] or "", deleted_at=at)
            if edge["edge_type"] in WIRE_TYPES:
                wires[edge["lineage_id"]].append(edge["edge_id"])
    for lid, retired in wires.items():
        graph_retirement_port.retire_wires_in(conn, lid, retired)
    edge_ids = [edge["edge_id"] for edge in edges]
    removed = node_ids + edge_ids
    if removed:
        conn.execute("DELETE FROM function_block_elements WHERE element_id=ANY(%s)", (removed,))
        conn.execute("DELETE FROM lineage_layout_positions WHERE object_id=ANY(%s)", (removed,))
    if edge_ids:
        conn.execute("DELETE FROM workspace_handoff_work WHERE edge_id=ANY(%s)", (edge_ids,))
        conn.execute("DELETE FROM lineage_edges WHERE edge_id=ANY(%s)", (edge_ids,))
    if node_ids:
        conn.execute("DELETE FROM lineage_program_work WHERE lineage_id=%s AND collection IN "
                     "('component_states','event_sources') AND key=ANY(%s)", (lineage_id, node_ids))
        conn.execute("DELETE FROM lineage_nodes WHERE node_id=ANY(%s)", (node_ids,))


def cleanup_edges(objects, cause):
    from . import delivery_storage
    from ..database import society_database

    if not objects:
        return
    with society_database().transaction() as conn:
        for item in objects:
            wire_id = item["resource_id"]
            decision = deletions.get(conn, "edge", wire_id)
            if not decision or decision["cause"] != cause:
                raise ValueError("Missing matching wire deletion")
            for table in delivery_storage.COLUMNS:
                conn.execute(f"DELETE FROM {table} WHERE lineage_id=%s AND wire_id=%s", (decision["parent_id"], wire_id))
