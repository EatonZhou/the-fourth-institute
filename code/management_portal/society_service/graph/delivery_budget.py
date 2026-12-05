"""Resident Route delivery budgets and idempotent admission receipts.

A reservation fences concurrent sends, including a send whose acknowledgement
was lost. Only an accepted message consumes the counter. Receipts survive a
reset so retrying an old message cannot deliver it or count it a second time.
No database lock is held while calling DeliverMessage.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any

from .. import publication_tasks as tasks
from management_common.limit_contract import (
    limit_reached,
    limit_remaining,
    normalize_optional_limit,
)

from management_portal.execution import transaction_facts

from .delivery_storage import COLUMNS


def _database():
    from ..state_store import get_lineage_data_store

    return get_lineage_data_store().database


@contextmanager
def _locked(lineage_id: str, wire_id: str, *, create=True):
    database = _database()
    with database.transaction() as connection:
        if create:
            edge = connection.execute(
                "SELECT edge_id FROM lineage_edges WHERE lineage_id=%s AND edge_id=%s FOR SHARE",
                (lineage_id, wire_id),
            ).fetchone()
            from management_common.state import deletions
            if not edge and deletions.get(connection, "edge", wire_id):
                from management_common.operation.errors import OperationError
                raise OperationError("Lineage route was deleted", code="instruction.conflict",
                                     http_status=409, commit_state="not_committed")
            connection.execute(
                "INSERT INTO wire_delivery_budgets(lineage_id,wire_id) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                (lineage_id, wire_id),
            )
        budget = connection.execute(
            "SELECT generation FROM wire_delivery_budgets WHERE lineage_id=%s AND wire_id=%s FOR UPDATE",
            (lineage_id, wire_id),
        ).fetchone()
        generation = budget["generation"] if budget else None
        yield connection, generation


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
            """SELECT b.wire_id,b.generation,
            COUNT(*) FILTER (WHERE r.status='sent' AND r.generation=b.generation) AS sent_count,
            COUNT(*) FILTER (WHERE r.status='reserved') AS reserved_count
            FROM wire_delivery_budgets b LEFT JOIN wire_delivery_receipts r
              ON r.lineage_id=b.lineage_id AND r.wire_id=b.wire_id
            WHERE b.lineage_id=%s AND b.wire_id=ANY(%s)
            GROUP BY b.wire_id,b.generation""",
            (lineage_id, list(configs)),
        ).fetchall()
    states = {row["wire_id"]: dict(row) for row in rows}
    result = {}
    for wire_id, config in configs.items():
        state = states.get(
            wire_id, {"generation": 0, "sent_count": 0, "reserved_count": 0}
        )
        maximum = normalize_optional_limit(config.get("max_messages"))
        result[wire_id] = {
            **state,
            "max_messages": maximum,
            "remaining_messages": limit_remaining(maximum, state["sent_count"]),
            "message_limit_reached": limit_reached(maximum, state["sent_count"]),
        }
    return result


def reserve(
    lineage_id: str, wire_id: str, message_id: str, maximum: int | None, caller: str = ""
) -> dict[str, Any]:
    with _locked(lineage_id, wire_id) as (connection, generation):
        receipt = connection.execute(
            "SELECT status,accepted_message_id,instruction_id,failure_reason FROM wire_delivery_receipts WHERE lineage_id=%s AND wire_id=%s AND message_id=%s",
            (lineage_id, wire_id, message_id),
        ).fetchone()
        if receipt:
            return dict(receipt)
        used = connection.execute(
            """SELECT count(*) AS used FROM wire_delivery_receipts
            WHERE lineage_id=%s AND wire_id=%s AND (status='reserved' OR (status='sent' AND generation=%s))""",
            (lineage_id, wire_id, generation),
        ).fetchone()["used"]
        if limit_reached(maximum, used):
            return {"status": "limited"}
        from management_portal.hatg.routing import assign_instruction_id
        prior = connection.execute(
            """SELECT instruction_id FROM instruction_executions
            WHERE scope_kind='caller' AND scope_id=caller AND caller=%s
              AND instruction='DeliverMessage' AND request_key=%s""",
            (caller, "lineage-delivery:" + message_id),
        ).fetchone() if caller else None
        instruction_id = assign_instruction_id({"instruction": "DeliverMessage", "arguments": {}},
                                               reuse=prior["instruction_id"] if prior else "")
        if not instruction_id:
            raise RuntimeError("Cannot reserve DeliverMessage instruction")
        connection.execute(
            "INSERT INTO wire_delivery_receipts(lineage_id,wire_id,message_id,generation,status,instruction_id) VALUES (%s,%s,%s,%s,'reserved',%s)",
            (lineage_id, wire_id, message_id, generation, instruction_id),
        )
        _changed(lineage_id)
        return {"status": "reserved", "instruction_id": instruction_id}


def accept(
    lineage_id: str, wire_id: str, message_id: str, accepted_message_id: str, *, notify: bool = True
) -> None:
    with _locked(lineage_id, wire_id, create=False) as (connection, generation):
        if generation is None:
            return
        changed = connection.execute(
            """UPDATE wire_delivery_receipts SET status='sent',generation=%s,accepted_message_id=%s
            WHERE lineage_id=%s AND wire_id=%s AND message_id=%s AND status='reserved'""",
            (generation, accepted_message_id, lineage_id, wire_id, message_id),
        )
        if changed.rowcount and notify:
            _changed(lineage_id)


def release(lineage_id: str, wire_id: str, message_id: str, *, notify: bool = True) -> None:
    """Release only a send known not to have committed; unknown sends stay fenced."""
    with _locked(lineage_id, wire_id, create=False) as (connection, _generation):
        changed = connection.execute(
            "DELETE FROM wire_delivery_receipts WHERE lineage_id=%s AND wire_id=%s AND message_id=%s AND status='reserved'",
            (lineage_id, wire_id, message_id),
        )
        if changed.rowcount and notify:
            _changed(lineage_id)


def reset_generation(
    lineage_id: str, wire_id: str, config: dict[str, Any]
) -> dict[str, Any]:
    """Advance the budget for a Route validated under the caller's authority."""
    with _locked(lineage_id, wire_id) as (connection, _generation):
        connection.execute(
            "UPDATE wire_delivery_budgets SET generation=generation+1 WHERE lineage_id=%s AND wire_id=%s",
            (lineage_id, wire_id),
        )
        _changed(lineage_id)
    return views(lineage_id, {wire_id: config})[wire_id]


def forget(lineage_id: str, wire_ids: set[str]) -> None:
    if wire_ids:
        with _database().transaction() as connection:
            for table in COLUMNS:
                connection.execute(
                    f"DELETE FROM {table} WHERE lineage_id=%s AND wire_id=ANY(%s)",
                    (lineage_id, list(wire_ids)),
                )


def move(source_id: str, target_id: str, wire_ids: set[str]) -> None:
    if wire_ids:
        with _database().transaction() as connection:
            for table in COLUMNS:
                connection.execute(
                    f"UPDATE {table} SET lineage_id=%s WHERE lineage_id=%s AND wire_id=ANY(%s)",
                    (target_id, source_id, list(wire_ids)),
                )


def reserved(connection, lineage_id=None):
    clause = " AND lineage_id=%s" if lineage_id is not None else ""
    return connection.execute(
        "SELECT lineage_id,wire_id,message_id FROM wire_delivery_receipts WHERE status='reserved'" + clause,
        (lineage_id,) if lineage_id is not None else (),
    ).fetchall()


def reservation_outcome(connection, lineage_id, wire_id, message_id, *, quiescent=False):
    """Only a durable acceptance or terminal rejection is decisive during live sends."""
    edge = connection.execute(
        """SELECT e.target_node_id,r.instruction_id,r.reserved_at < now()-interval '1 day' AS overdue FROM lineage_edges e JOIN wire_delivery_receipts r
        ON (r.lineage_id,r.wire_id)=(e.lineage_id,e.edge_id)
        WHERE (r.lineage_id,r.wire_id,r.message_id)=(%s,%s,%s) AND r.status='reserved'""",
        (lineage_id, wire_id, message_id)).fetchone()
    if not edge:
        return "held"
    recipient = edge["target_node_id"]
    states = connection.execute("SELECT resident_id FROM conversation_input_states WHERE message_id=%s",
                                (message_id,)).fetchall()
    if states:
        return "sent" if {s["resident_id"] for s in states} == {recipient} else "held"
    waiting = connection.execute(f"""
        SELECT 1 FROM lineage_program_work WHERE lineage_id=%s AND collection='event_wires' AND key=%s
        UNION ALL SELECT 1 FROM resident_prepared_inputs WHERE message_id=%s
        UNION ALL SELECT 1 FROM {tasks.table()} WHERE kind='{tasks.DELIVERY}' AND state IN {tasks.ACTIVE}
          AND subject=%s AND payload->>'message_id'=%s
        UNION ALL SELECT 1 FROM resident_mailbox WHERE resident_id=%s AND message_id=%s
        UNION ALL SELECT 1 FROM {transaction_facts.input_facts()} i WHERE i.message_id=%s
        UNION ALL SELECT 1 FROM trigger_path_steps WHERE kind='resident' AND node_id=%s AND input_message_id=%s
        UNION ALL SELECT 1 FROM instruction_executions WHERE instruction='DeliverMessage' AND (instruction_id=%s OR request_key=%s)
          AND (status IS DISTINCT FROM 'failed' OR references_json <> '{{}}'::jsonb
               OR error_json->>'commit_state'='committed' OR error_json#>>'{{details,domain_committed}}'='true'
               OR (error_json->>'commit_state' IS DISTINCT FROM 'not_committed' AND NOT %s))
        LIMIT 1
    """, (lineage_id, wire_id, message_id, recipient, message_id, recipient, message_id, message_id, recipient, message_id,
          edge["instruction_id"], "lineage-delivery:" + message_id, edge["overdue"] and not quiescent)).fetchone()
    if waiting:
        return "held"
    if not edge["instruction_id"]:
        return "held"
    if edge["overdue"] and not quiescent:
        return "failed"
    if quiescent or connection.execute("""
        SELECT 1 FROM instruction_executions WHERE instruction='DeliverMessage' AND instruction_id=%s
          AND status='failed' AND error_json->>'commit_state'='not_committed'
    """, (edge["instruction_id"],)).fetchone():
        return "release"
    # A timed-out remote owner can still receive the request. Absence alone
    # proves non-delivery only during a coordinated, quiescent cutover.
    return "held"


def reconcile(lineage_id):
    with _database().read() as connection:
        candidates = reserved(connection, lineage_id)
    for row in candidates:
        key = (lineage_id, row["wire_id"], row["message_id"])
        with _database().transaction() as connection:
            if not connection.execute("SELECT 1 FROM wire_delivery_budgets WHERE lineage_id=%s AND wire_id=%s FOR UPDATE",
                                      key[:2]).fetchone():
                continue
            result = reservation_outcome(connection, *key)
            if result == "sent":
                accept(*key, row["message_id"])
            elif result == "release":
                release(*key)
            elif result == "failed":
                connection.execute("""UPDATE wire_delivery_receipts SET status='failed',
                    failure_reason='No delivery evidence after 24 hours' WHERE lineage_id=%s AND wire_id=%s
                    AND message_id=%s AND status='reserved'""", key)
                _changed(lineage_id)
