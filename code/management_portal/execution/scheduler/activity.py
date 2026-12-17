"""Current execution cards and ordered, unacknowledged Chat outputs."""
from __future__ import annotations

from typing import Any

from management_common.location_records import located_record
from management_common.portal.database import portal_database

from ..event_projection import DEFAULT_RUNTIME_DETAIL_LIMIT, activity_window, last_runtime_details, project_events
from .rows import compact_json


def project_activity(connection: Any, event: dict[str, Any]) -> bool:
    """The caller holds the execution claim until event and projection commit together."""
    execution_id = event["execution_id"]
    projection = project_events([event], execution_id)
    changed = False
    for output in projection["outputs"]:
        inserted = connection.execute(
            "INSERT INTO execution_pending_outputs (execution_id, output_id, payload) "
            "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING RETURNING output_id",
            (execution_id, output["output_id"], compact_json(output)),
        ).fetchone()
        changed |= inserted is not None
    if incoming := projection["runtime_details"]:
        row = connection.execute(
            "SELECT details FROM execution_activity WHERE execution_id=%s", (execution_id,),
        ).fetchone()
        previous = located_record(row["details"]) if row else []
        window = activity_window(previous, incoming)
        if window != previous:
            connection.execute(
                "INSERT INTO execution_activity VALUES (%s, %s) ON CONFLICT (execution_id) "
                "DO UPDATE SET details=EXCLUDED.details", (execution_id, compact_json(window)),
            )
            changed = True
    return changed


def read_activity(execution_id: str, *, runtime_limit=DEFAULT_RUNTIME_DETAIL_LIMIT):
    with portal_database(schema="execution_runtime").connect() as connection:
        row = connection.execute(
            "SELECT (SELECT details FROM execution_activity WHERE execution_id=%s) AS details, "
            "(SELECT jsonb_agg(payload ORDER BY position) FROM execution_pending_outputs "
            " WHERE execution_id=%s) AS outputs", (execution_id, execution_id),
        ).fetchone()
    return {"execution_id": execution_id, "outputs": located_record(row["outputs"] or []),
            "runtime_details": last_runtime_details(located_record(row["details"] or []), runtime_limit)}


def acknowledge_outputs(execution_id: str, pending: list[str]) -> None:
    with portal_database(schema="execution_runtime").connect() as connection:
        connection.execute(
            "DELETE FROM execution_pending_outputs WHERE execution_id=%s AND output_id=ANY(%s)",
            (execution_id, pending),
        )
        connection.commit()
