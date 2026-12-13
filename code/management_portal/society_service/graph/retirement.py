"""Retire a deleted graph object's queued work in the definition transaction."""

from __future__ import annotations

from management_common.clock import utc_now_iso
from .. import program_work_storage
from . import delivery_storage, paths
from ..lineage.effect_script_journal import (
    ensure_deletion_can_settle as ensure_deletion_can_settle,
    settle_delivery_activations,
)


def discard_queued_events_in(connection, lineage_id, wire_ids):
    work = program_work_storage.ProgramWork(connection, lineage_id)
    for wire_id in sorted(wire_ids):
        wire = work["event_wires"].pop(wire_id, {})
        for delivery in wire.get("pending_events", []):
            event = delivery["event"]
            settle_delivery_activations(
                lineage_id,
                wire_id,
                event["id"],
                status="cancelled",
                reason="Source wire removed",
                occurred_at=utc_now_iso(),
                connection=connection,
            )
            paths.settle_delivery_in(
                connection, lineage_id, wire_id, delivery, status="cancelled"
            )
    work.flush()
    return work.changed


def retire_wires_in(connection, lineage_id, wire_ids):
    if not wire_ids:
        return
    discard_queued_events_in(connection, lineage_id, wire_ids)
    for table in delivery_storage.COLUMNS:
        connection.execute(
            f"DELETE FROM {table} WHERE lineage_id=%s AND wire_id=ANY(%s)",
            (lineage_id, list(wire_ids)),
        )
    connection.execute(
        "DELETE FROM lineage_program_work WHERE lineage_id=%s AND collection='expired_deliveries' AND key=ANY(%s)",
        (lineage_id, list(wire_ids)),
    )


def retire_deleted_backlog(lineage_id, program):
    from ..state_store import get_lineage_data_store

    live_wires = {wire["id"] for wire in program.get("wires", ())}
    live_wires.update(
        route["wire_id"]
        for source in program.get("event_sources", {}).values()
        for route in source.get("subscriber_routes", ())
    )
    with get_lineage_data_store().database.transaction() as connection:
        rows = connection.execute(
            """
            SELECT DISTINCT d.key AS wire_id FROM lineage_program_work d
            WHERE d.collection='event_wires' AND d.lineage_id=%s AND NOT (d.key=ANY(%s)) AND NOT EXISTS (
                SELECT FROM lineage_edges e WHERE (e.lineage_id,e.edge_id)=(d.lineage_id,d.key)
)
        """,
            (lineage_id, list(live_wires)),
        ).fetchall()
        retire_wires_in(connection, lineage_id, [r["wire_id"] for r in rows])
