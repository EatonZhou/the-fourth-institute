"""Current execution cards and ordered, unacknowledged Chat outputs."""
from __future__ import annotations

from typing import Any

from management_common.location_records import located_record
from management_common.portal.database import portal_database

from .. import runtime_details
from .rows import compact_json


def store_activity(connection: Any, projection: dict[str, Any]) -> bool:
    """The caller holds the execution claim until event and projection commit together."""
    execution_id = projection["execution_id"]
    changed = False
    for output in projection["outputs"]:
        inserted = connection.execute(
            "INSERT INTO execution_pending_outputs (execution_id, output_id, payload) "
            "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING RETURNING output_id",
            (execution_id, output["output_id"], compact_json(output)),
        ).fetchone()
        changed |= inserted is not None
    if incoming := projection["runtime_details"]:
        # The claim serializes writers. Ordinary cards need only order, identity
        # and pin state to decide eviction. Never fetch or rewrite unrelated bodies.
        rows = connection.execute(
            "SELECT card_key, position, pinned FROM execution_activity_cards "
            "WHERE execution_id=%s ORDER BY position", (execution_id,),
        ).fetchall()
        previous = [(tuple(r["card_key"]), r["position"], r["pinned"], None) for r in rows]
        window = runtime_details.merge_cards(previous, incoming)
        removed = {r["position"] for r in rows}.difference(card[1] for card in window)
        updates = [dict(card_key=key, position=pos, pinned=pin, detail=detail)
                   for key, pos, pin, detail in window if detail is not None]
        if removed or updates:
            # Positions never overlap between eviction and insertion in one merge.
            written = connection.execute(
                """WITH evicted AS (
                       DELETE FROM execution_activity_cards WHERE execution_id=%s AND position=ANY(%s)
                   )
                   INSERT INTO execution_activity_cards AS c (execution_id, position, card_key, pinned, detail)
                   SELECT %s, position, card_key, pinned, detail FROM jsonb_to_recordset(%s::jsonb)
                       AS incoming(position bigint, card_key jsonb, pinned boolean, detail jsonb)
                   ON CONFLICT (execution_id, position) DO UPDATE
                   SET pinned=excluded.pinned, detail=excluded.detail
                   WHERE c.detail IS DISTINCT FROM excluded.detail RETURNING position""",
                (execution_id, list(removed), execution_id, compact_json(updates)),
            ).fetchone()
            changed |= bool(removed) or written is not None
    return changed


def read_activity(execution_id: str, *, runtime_limit=runtime_details.DEFAULT_RUNTIME_DETAIL_LIMIT):
    with portal_database(schema="execution_runtime").connect() as connection:
        row = connection.execute(
            "SELECT (SELECT jsonb_agg(detail ORDER BY position) FROM execution_activity_cards "
            " WHERE execution_id=%s) AS details, "
            "(SELECT jsonb_agg(payload ORDER BY position) FROM execution_pending_outputs "
            " WHERE execution_id=%s) AS outputs", (execution_id, execution_id),
        ).fetchone()
    return {"execution_id": execution_id, "outputs": located_record(row["outputs"] or []),
            "runtime_details": runtime_details.last_runtime_details(located_record(row["details"] or []), runtime_limit)}


def acknowledge_outputs(execution_id: str, pending: list[str]) -> None:
    with portal_database(schema="execution_runtime").connect() as connection:
        connection.execute(
            "DELETE FROM execution_pending_outputs WHERE execution_id=%s AND output_id=ANY(%s)",
            (execution_id, pending),
        )
        connection.commit()
