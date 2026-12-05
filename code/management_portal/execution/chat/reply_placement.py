"""Chat reply placement, independent of the execution's original input.

Only a confirmed user-authored Provider append in the same durable trace can
change the display request. Resident collaboration does not replace that request.
Mailbox arrival, timestamps and current runtime state cannot.
Execution outcome/retry associations remain untouched.
"""
from __future__ import annotations

from typing import Any



def message_placements(connection: Any, segment_ids: list[str], message_ids: list[str]):
    """Read occurrence, contextual input and reply placement in one indexed batch."""
    return connection.execute(
        "SELECT position_id(p.source_key) AS segment_id,a.agent_id,p.ordinal,p.context_request,p.display_request,"
        "p.author_agent FROM chat_message_positions p JOIN agents a ON a.trace_sequence_key=p.sequence_key "
        "WHERE p.source_key=ANY(ARRAY(SELECT position_key(id) FROM unnest(%s::text[]) ids(id))) "
        "AND p.message_id=ANY(%s) AND (p.source_kind='notice' OR a.agent_id=p.author_agent)",
        (segment_ids, message_ids),
    ).fetchall()


def reply_windows(connection: Any, windows: list[tuple]) -> list[tuple]:
    """Resolve a requested display input to its execution reply window in batch."""
    if not windows:
        return []
    rows = connection.execute(
        "SELECT requested.sequence_id,requested.message_id, "
        "COALESCE(primary_input.message_id,requested.message_id) AS reply_to, "
        "(SELECT MIN(p.ordinal) FROM chat_positions p WHERE p.sequence_id=requested.sequence_id "
        "AND p.typed_append AND p.work_execution=source_work.execution_id "
        "AND p.ordinal>requested.after_ordinal) AS end_ordinal "
        "FROM unnest(%s::text[],%s::text[],%s::bigint[],%s::text[]) requested(sequence_id,message_id,after_ordinal,agent_id) "
        "JOIN chat_positions current ON current.sequence_id=requested.sequence_id "
        "AND current.message_id=requested.message_id AND current.source_kind='segment' "
        # An inherited input keeps the reservation of its originating Agent.
        "CROSS JOIN LATERAL (SELECT coalesce(current.work_execution,CASE "
        "WHEN current.author_agent=requested.agent_id THEN current.primary_execution ELSE ("
        "SELECT i.execution_id FROM execution_inputs i JOIN executions e USING(execution_id) "
        "WHERE i.message_id=current.message_id AND i.role='primary' AND e.agent_id=current.author_agent "
        "ORDER BY e.created_at DESC,e.execution_id DESC LIMIT 1) END) AS execution_id) source_work "
        "LEFT JOIN execution_inputs primary_input ON primary_input.execution_id=source_work.execution_id "
        "AND primary_input.role='primary'",
        ([w[2] for w in windows], [w[1] for w in windows], [w[3] for w in windows], [w[0] for w in windows]),
    ).fetchall()
    resolved = {(str(row['sequence_id']), str(row['message_id'])): row for row in rows}
    result = []
    for agent, message, sequence, start, end in windows:
        row = resolved.get((sequence, message))
        reply_to = str(row['reply_to']) if row else message
        if row and row['end_ordinal'] is not None:
            end = min(end, int(row['end_ordinal']) - 1)
        result.append((agent, message, sequence, start, end, reply_to))
    return result
