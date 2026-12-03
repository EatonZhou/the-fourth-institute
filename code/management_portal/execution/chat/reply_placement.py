"""Chat reply placement, independent of the execution's original input.

Only a confirmed user-authored Provider append in the same durable trace can
change the display request. Resident collaboration does not replace that request.
Mailbox arrival, timestamps and current runtime state cannot.
Execution outcome/retry associations remain untouched.
"""
from __future__ import annotations

from typing import Any

from ..conversation_projection import TYPED_BY_USER


def message_contexts(connection: Any, segment_ids: list[str], message_ids: list[str]) -> dict[str, dict]:
    """Durable trace position and the work containing a received side input.

    Context is an occurrence, not reply ownership. Confirmed collaboration and
    synchronous Portal exchanges retain their position without becoming requests.
    """
    rows = connection.execute(
        "SELECT position.source_id AS segment_id,trace.agent_id,position.ordinal,context.message_id AS context_id "
        "FROM chat_positions position LEFT JOIN segments source "
        "ON source.segment_id=position.source_id AND position.source_kind='segment' "
        "JOIN agent_trace_ids trace ON trace.trace_sequence_id=position.sequence_id "
        "AND (source.segment_id IS NULL OR trace.agent_id=source.created_by_agent_id) "
        "LEFT JOIN LATERAL (SELECT candidate.message_id FROM chat_positions candidate "
        "JOIN segments input ON input.segment_id=candidate.source_id "
        "LEFT JOIN LATERAL (SELECT primary_input.execution_id FROM execution_inputs primary_input "
        "JOIN executions execution USING(execution_id) WHERE primary_input.message_id=candidate.message_id "
        "AND primary_input.role='primary' AND execution.agent_id=trace.agent_id "
        "ORDER BY execution.created_at DESC LIMIT 1) reserved ON TRUE "
        # Keep eligibility inside the lateral query. An ON filter alone can
        # search the entire preceding trace even for an ordinary model reply.
        "WHERE ((source.metadata_json->>'kind'='appended_provider_input' "
        f"AND NOT ({TYPED_BY_USER.format(metadata='source.metadata_json')})) "
        "OR (NULLIF(source.execution_id,'') IS NULL AND ("
        "(position.segment_type='input' AND EXISTS (SELECT 1 FROM chat_positions receipt "
        "WHERE receipt.sequence_id=position.sequence_id AND receipt.source_kind<>'sync' AND receipt.segment_type='harness' "
        "AND receipt.reply_to=position.message_id)) "
        "OR (position.segment_type='harness' AND position.reply_to IS NOT NULL)))) "
        "AND candidate.sequence_id=position.sequence_id AND candidate.source_kind='segment' "
        "AND candidate.segment_type='input' AND candidate.ordinal<position.ordinal "
        "AND ((input.metadata_json->>'kind'='appended_provider_input' "
        f"AND {TYPED_BY_USER.format(metadata='input.metadata_json')}) OR reserved.execution_id IS NOT NULL) "
        "AND (NULLIF(source.execution_id,'') IS NULL "
        "OR source.execution_id=COALESCE(NULLIF(input.execution_id,''),reserved.execution_id)) "
        "ORDER BY candidate.ordinal DESC LIMIT 1) context ON TRUE "
        "WHERE position.message_id=ANY(%s) AND position.source_key=ANY(ARRAY(SELECT position_key(id) FROM unnest(%s::text[]) ids(id))) "
        "AND position.source_kind<>'sync'", (message_ids, segment_ids),
    ).fetchall()
    return {str(row['segment_id']): {
        'conversation_position': {'resident_id': str(row['agent_id']), 'ordinal': int(row['ordinal'])},
        **({'conversation_context': {'request_message_id': str(row['context_id'])}} if row['context_id'] else {}),
    } for row in rows}


def reply_placements(connection: Any, segment_ids: list[str]) -> dict[str, str]:
    rows = connection.execute(
        "WITH outputs AS ("
        "SELECT model.segment_id,model.execution_id,model.created_by_agent_id,occurrence.sequence_id,occurrence.ordinal "
        # Resolve the few requested models first, then probe their physical memberships.
        "FROM segments model JOIN LATERAL (SELECT seq.sequence_id, member.ordinal "
        "FROM sequence_member_keys member JOIN sequences seq USING(sequence_key) "
        "WHERE member.segment_key=model.segment_key OFFSET 0) occurrence ON TRUE "
        "WHERE model.segment_id=ANY(%s) AND model.segment_type='model' "
        "UNION ALL "
        # Question-only cards and subagent results are outputs at their own trace position.
        # Other operation cards may describe an entire execution.
        "SELECT notice.operation_id,notice.execution_id,notice.agent_id,"
        "occurrence.sequence_id,occurrence.ordinal "
        "FROM agent_artifacts notice JOIN positioned_operations occurrence USING(operation_id) "
        "WHERE occurrence.source_kind='notice' AND notice.operation_id=ANY(%s) AND notice.kind='notice' "
        "AND ((notice.metadata#>'{message,parts}') @> '[{\"type\":\"subagent_run\"}]'::jsonb "
        "OR (notice.metadata#>'{message,parts}') @> '[{\"type\":\"async_questions\"}]'::jsonb)) "
        "SELECT output.segment_id, appended.message_id FROM outputs output "
        "JOIN agent_trace_ids trace ON trace.trace_sequence_id=output.sequence_id AND trace.agent_id=output.created_by_agent_id "
        # Find this execution's inputs before ordering their few trace
        # positions. Starting with the trace walks all old outputs per reply.
        "CROSS JOIN LATERAL (SELECT position.message_id FROM LATERAL ("
        "SELECT segment_id,metadata_json FROM segments "
        "WHERE execution_id=output.execution_id AND execution_id<>'' "
        "AND created_by_agent_id=output.created_by_agent_id OFFSET 0) input "
        "JOIN LATERAL (SELECT message_id,ordinal FROM chat_positions "
        "WHERE source_key=position_key(input.segment_id) AND sequence_id=output.sequence_id "
        "AND source_kind='segment' OFFSET 0) position ON TRUE "
        "WHERE input.metadata_json->>'kind'='appended_provider_input' "
        f"AND {TYPED_BY_USER.format(metadata='input.metadata_json')} "
        "AND position.ordinal<output.ordinal "
        "ORDER BY position.ordinal DESC LIMIT 1) appended",
        (segment_ids, segment_ids),
    ).fetchall()
    return {str(row['segment_id']): str(row['message_id']) for row in rows if row['message_id']}


def reply_windows(connection: Any, windows: list[tuple]) -> list[tuple]:
    """Resolve a requested display input to its execution reply window in batch."""
    if not windows:
        return []
    rows = connection.execute(
        "SELECT requested.sequence_id,requested.message_id, source.execution_id, "
        "COALESCE(primary_input.message_id,requested.message_id) AS reply_to, "
        "(SELECT MIN(position.ordinal) FROM LATERAL ("
        "SELECT segment_id,metadata_json FROM segments "
        "WHERE execution_id=COALESCE(NULLIF(source.execution_id,''), reservation.execution_id) "
        "AND execution_id<>'' OFFSET 0) appended "
        "JOIN LATERAL (SELECT ordinal FROM chat_positions "
        "WHERE source_key=position_key(appended.segment_id) AND sequence_id=requested.sequence_id "
        "AND source_kind='segment' OFFSET 0) position ON TRUE "
        "WHERE appended.metadata_json->>'kind'='appended_provider_input' "
        f"AND {TYPED_BY_USER.format(metadata='appended.metadata_json')} "
        "AND position.ordinal>requested.after_ordinal) AS end_ordinal "
        "FROM unnest(%s::text[],%s::text[],%s::bigint[]) requested(sequence_id,message_id,after_ordinal) "
        "JOIN chat_positions current ON current.sequence_id=requested.sequence_id "
        "AND current.message_id=requested.message_id AND current.source_kind='segment' "
        "JOIN segments source ON source.segment_id=current.source_id "
        "LEFT JOIN LATERAL (SELECT input.execution_id FROM execution_inputs input "
        "JOIN executions execution USING(execution_id) WHERE input.message_id=requested.message_id "
        "AND input.role='primary' AND execution.agent_id=source.created_by_agent_id "
        "ORDER BY execution.created_at DESC LIMIT 1) reservation ON TRUE "
        "LEFT JOIN execution_inputs primary_input ON primary_input.execution_id=COALESCE(NULLIF(source.execution_id,''), reservation.execution_id) "
        "AND primary_input.role='primary'",
        ([w[2] for w in windows], [w[1] for w in windows], [w[3] for w in windows]),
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
