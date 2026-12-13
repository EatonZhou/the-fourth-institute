"""Prepare path-scoped notifications with the transition, then deliver after commit."""
from collections import defaultdict

from .data_definitions import definition_from_connection
from .primitives import make_event
from .program_contracts import _program_event_source_contract_fingerprint
from .program_queries import _compiled_program


def finished_items_in(connection, lineage_id, path_id, resident_steps, at):
    statuses = defaultdict(list)
    for step in resident_steps:
        statuses[step["node_id"]].append(step["status"])
    completed = {node for node, states in statuses.items() if all(s == "completed" for s in states)}
    if not completed:
        return {}
    lineage = definition_from_connection(connection, lineage_id)
    pending = {}
    for source_id, source in _compiled_program(lineage)["event_sources"].items():
        if source.get("event_type") != "residents.all_finished":
            continue
        if source.get("trigger_path_id", "$trigger_path.id") not in ("$trigger_path.id", path_id):
            continue
        expected = set(source.get("resident_ids") or [])
        if expected and expected <= completed:
            pending["all_finished:" + source_id] = {
                "kind": "all_finished", "source_id": source_id,
                "source_contract": _program_event_source_contract_fingerprint(source),
                "resident_ids": sorted(expected), "actor": lineage.get("leader_resident_id") or "",
                "occurred_at": at,
            }
    if pending:
        from ..background_tasks import schedule_program
        schedule_program(connection, lineage_id)
    return pending


def deliver(lineage_id, path_id, item):
    if item["kind"] == "failed_path":
        from ..domain_ports import failure_notification_port
        failure_notification_port.notify_failed_path(path_id)
        return
    if item["kind"] != "all_finished":
        raise ValueError("Unknown trigger path notification kind")
    from ..domain_ports import program_dispatch_port
    source_id = item["source_id"]
    residents = item["resident_ids"]
    event = make_event("residents.all_finished", occurred_at=item["occurred_at"],
                       payload={"trigger_path_id": path_id, "resident_ids": residents,
                                "resident_count": len(residents)}, correlation=f"{source_id}:{path_id}")
    program_dispatch_port.dispatch_lineage_program_event(lineage_id, source_id, event, item["actor"],
                                  cursor=f"resident-run-finished:{path_id}",
                                  expected_event_source_contract=item["source_contract"])


def drain_path(lineage_id, path_id):
    from ..state_store import get_lineage_data_store
    from ..graph.path_storage import work_in, encode
    db = get_lineage_data_store().database
    with db.read() as connection:
        row = connection.execute(
            "SELECT checkpoint_json->'outbox' AS items FROM trigger_path_work "
            "WHERE lineage_id=%s AND trigger_path_id=%s", (lineage_id, path_id),
        ).fetchone()
    for key, item in (row["items"] if row and row["items"] else {}).items():
        deliver(lineage_id, path_id, item)
        with db.transaction() as connection:
            work = work_in(connection, path_id)
            if not work or work.get("outbox", {}).get(key) != item:
                continue
            del work["outbox"][key]
            if not work["outbox"] and connection.execute(
                "DELETE FROM trigger_path_work w USING trigger_paths p WHERE w.trigger_path_id=%s "
                "AND p.trigger_path_id=w.trigger_path_id AND p.status<>'active'", (path_id,),
            ).rowcount:
                continue
            connection.execute("UPDATE trigger_path_work SET checkpoint_json=%s WHERE trigger_path_id=%s",
                               (encode(work), path_id))


def drain_lineage(lineage_id):
    from ..state_store import get_lineage_data_store
    with get_lineage_data_store().database.read() as connection:
        paths = connection.execute(
            "SELECT trigger_path_id FROM trigger_path_work WHERE lineage_id=%s "
            "AND checkpoint_json->'outbox' <> '{}'::jsonb ORDER BY trigger_path_id", (lineage_id,),
        ).fetchall()
    for row in paths:
        drain_path(lineage_id, row["trigger_path_id"])
