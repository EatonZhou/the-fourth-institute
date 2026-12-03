"""Immutable receipts stored with the execution or admitted message that owns them."""
from management_common.json_columns import json_text

KINDS = ("execution_submission", "input_accepted", "execution_completion", "input_retry",
         "execution_handoff", "provider_turn_ended", "execution_continuation")


def put_fact(connection, execution_id, *, kind, data, created_at, message_id=None):
    if kind == "input_retry_member" and message_id:
        table, predicate, params = "execution_inputs", " AND message_id=%s", (execution_id, message_id)
    elif kind in KINDS and message_id is None:
        table, predicate, params = "executions", "", (execution_id,)
    else:
        raise ValueError("Invalid execution receipt")
    encoded = json_text(data, ensure_ascii=False)
    stored = connection.execute(
        f"UPDATE {table} SET {kind}=jsonb_build_object('at',%s::timestamptz,'data',%s::jsonb) "
        f"WHERE execution_id=%s{predicate} AND {kind} IS NULL", (created_at, encoded, *params),
    )
    if not stored.rowcount and not connection.execute(
        f"SELECT 1 FROM {table} WHERE execution_id=%s{predicate} AND {kind}->'data'=%s::jsonb",
        (*params, encoded),
    ).fetchone():
        raise ValueError("Execution receipt missing its owner or refers to different facts")
