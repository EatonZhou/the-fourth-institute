"""Accepted Route messages, counted atomically by the Resident intake owner."""
from __future__ import annotations

from typing import Any

from management_common.operation.errors import OperationError
from management_common.limit_contract import (
    limit_reached,
    limit_remaining,
    normalize_optional_limit,
)



from .delivery_storage import COLUMNS


def _database():
    from ..state_store import get_lineage_data_store

    return get_lineage_data_store().database


def _changed(lineage_id: str) -> None:
    from ..changes import lineage_changed

    _database().after_commit(lambda: lineage_changed(lineage_id, runtime=True))


def views(
    lineage_id: str, configs: dict[str, dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    if not configs:
        return {}
    with _database().read() as connection:
        rows = connection.execute(
            "SELECT wire_id,generation,sent_count FROM wire_delivery_budgets "
            "WHERE lineage_id=%s AND wire_id=ANY(%s)",
            (lineage_id, list(configs)),
        ).fetchall()
    states = {row["wire_id"]: dict(row) for row in rows}
    result = {}
    for wire_id, config in configs.items():
        state = states.get(
            wire_id, {"generation": 0, "sent_count": 0}
        )
        maximum = normalize_optional_limit(config.get("max_messages"))
        result[wire_id] = {
            **state,
            "max_messages": maximum,
            "remaining_messages": limit_remaining(maximum, state["sent_count"]),
            "message_limit_reached": limit_reached(maximum, state["sent_count"]),
        }
    return result


def admit(connection, lineage_id, wire_id, maximum):
    """Charge one newly accepted input on its transaction, serializing with resets."""
    row = connection.execute("""
        INSERT INTO wire_delivery_budgets(lineage_id,wire_id,sent_count)
        SELECT %s,%s,1 WHERE %s::bigint IS NULL OR %s::bigint > 0
        ON CONFLICT (lineage_id,wire_id) DO UPDATE
        SET sent_count=wire_delivery_budgets.sent_count+1
        WHERE %s::bigint IS NULL OR wire_delivery_budgets.sent_count < %s
        RETURNING sent_count""",
        (lineage_id, wire_id, maximum, maximum, maximum, maximum),
    ).fetchone()
    if row is None:
        raise OperationError("Route message limit reached", code="instruction.conflict",
                             commit_state="not_committed", details={"reason": "message_limit_reached"})
    _changed(lineage_id)


def reset_generation(
    lineage_id: str, wire_id: str, config: dict[str, Any]
) -> dict[str, Any]:
    """Advance the budget for a Route validated under the caller's authority."""
    with _database().transaction() as connection:
        edge = connection.execute("SELECT 1 FROM lineage_edges WHERE lineage_id=%s AND edge_id=%s FOR SHARE",
                                  (lineage_id, wire_id)).fetchone()
        if not edge:
            from management_common.state import deletions
            if deletions.get(connection, "edge", wire_id):
                raise OperationError("Lineage route was deleted", code="instruction.conflict",
                                     http_status=409, commit_state="not_committed")
        connection.execute("""
            INSERT INTO wire_delivery_budgets(lineage_id,wire_id,generation) VALUES (%s,%s,1)
            ON CONFLICT(lineage_id,wire_id) DO UPDATE SET generation=wire_delivery_budgets.generation+1,sent_count=0
        """, (lineage_id, wire_id))
        _changed(lineage_id)
    return views(lineage_id, {wire_id: config})[wire_id]


def forget(lineage_id: str, wire_ids: set[str]) -> None:
    if wire_ids:
        with _database().transaction() as connection:
            connection.execute(
                "UPDATE instruction_executions SET recovery_key='' WHERE instruction='DeliverMessage' AND recovery_key=ANY(%s)",
                ([f"route:{lineage_id}:{wire}" for wire in wire_ids],),
            )
            for table in COLUMNS:
                connection.execute(
                    f"DELETE FROM {table} WHERE lineage_id=%s AND wire_id=ANY(%s)",
                    (lineage_id, list(wire_ids)),
                )


def move(source_id: str, target_id: str, wire_ids: set[str]) -> None:
    if wire_ids:
        with _database().transaction() as connection:
            for wire in wire_ids:
                connection.execute("UPDATE instruction_executions SET recovery_key=%s WHERE instruction='DeliverMessage' AND recovery_key=%s",
                                   (f"route:{target_id}:{wire}", f"route:{source_id}:{wire}"))
            for table in COLUMNS:
                connection.execute(
                    f"UPDATE {table} SET lineage_id=%s WHERE lineage_id=%s AND wire_id=ANY(%s)",
                    (target_id, source_id, list(wire_ids)),
                )
