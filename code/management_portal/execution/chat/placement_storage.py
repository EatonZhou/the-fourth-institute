"""Write-side Chat placement. All positions used by a decision belong to one locked trace."""
from __future__ import annotations

# A reservation may precede its trace input, or arrive after that input. The
# projecting SELECT handles the first ordering and the trigger handles the second.
def primary_execution(message: str, sequence: str) -> str:
    return f"""(SELECT e.execution_id FROM execution_inputs i JOIN executions e USING(execution_id)
        JOIN agents a ON a.agent_id=e.agent_id
        WHERE i.message_id={message} AND i.role='primary' AND a.trace_sequence_key={sequence}
        ORDER BY e.created_at DESC,e.execution_id DESC LIMIT 1)"""


FACT_COLUMNS = {
    "author_agent": "text",
    "work_execution": "text",
    "typed_append": "boolean",
    "place_output": "boolean",
    "primary_execution": "text",
}
RESULT_COLUMNS = {"display_request": "text", "context_request": "text"}
INDEXES = {
    "chat_position_source_idx": "ON chat_message_positions(source_key)",
    "chat_position_append_idx": "ON chat_message_positions(sequence_key,work_execution,ordinal) WHERE typed_append",
    "chat_position_context_idx": "ON chat_message_positions(sequence_key,ordinal) WHERE typed_append OR primary_execution IS NOT NULL",
}

DDL = """
CREATE FUNCTION project_chat_placement(trace bigint, from_ordinal bigint, receipt_inputs text[], until_ordinal bigint DEFAULT NULL)
RETURNS void LANGUAGE SQL AS $$
    WITH changed AS MATERIALIZED (
        SELECT p.* FROM chat_message_positions p
        WHERE p.sequence_key=trace AND p.ordinal BETWEEN from_ordinal AND coalesce(until_ordinal,9223372036854775807)
        UNION ALL
        SELECT p.* FROM chat_message_positions p
        WHERE p.sequence_key=trace AND p.segment_type='input'
          AND p.ordinal NOT BETWEEN from_ordinal AND coalesce(until_ordinal,9223372036854775807)
          AND p.message_id=ANY(receipt_inputs)
    ), desired AS MATERIALIZED (
        SELECT p.source_kind,p.source_key,
            CASE WHEN p.place_output AND p.work_execution IS NOT NULL THEN (
                SELECT a.message_id FROM chat_message_positions a
                WHERE a.sequence_key=trace AND a.typed_append AND a.author_agent=p.author_agent
                  AND a.work_execution=p.work_execution AND a.ordinal<p.ordinal
                ORDER BY a.ordinal DESC LIMIT 1
            ) END AS display_request,
            CASE WHEN (p.message_kind='appended_provider_input' AND NOT p.typed_append)
                OR ((p.work_execution IS NULL OR p.source_kind='notice') AND (
                    (p.segment_type='harness' AND p.reply_to IS NOT NULL)
                    OR (p.segment_type='input' AND EXISTS (
                        SELECT FROM chat_message_positions h WHERE h.sequence_key=trace
                        AND h.reply_to=p.message_id AND h.segment_type='harness'
                    ))
                )) THEN (
                    SELECT a.message_id FROM chat_message_positions a
                    WHERE a.sequence_key=trace AND (a.typed_append OR a.primary_execution IS NOT NULL)
                      AND a.ordinal<p.ordinal AND (p.work_execution IS NULL OR p.source_kind='notice'
                          OR p.work_execution=coalesce(a.work_execution,a.primary_execution))
                    ORDER BY a.ordinal DESC LIMIT 1
                ) END AS context_request
        FROM changed p
    )
    UPDATE chat_message_positions p SET display_request=d.display_request,context_request=d.context_request
    FROM desired d WHERE p.sequence_key=trace AND p.source_kind=d.source_kind AND p.source_key=d.source_key
      AND (p.display_request,p.context_request) IS DISTINCT FROM (d.display_request,d.context_request)
$$;

CREATE FUNCTION project_primary_chat_input() RETURNS trigger
LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
    trace bigint;
    earliest bigint;
BEGIN
    SELECT s.sequence_key INTO trace FROM executions e JOIN agents a USING(agent_id)
        JOIN sequences s ON s.sequence_key=a.trace_sequence_key
        WHERE e.execution_id=NEW.execution_id FOR UPDATE OF s;
    WITH changed AS (
        UPDATE chat_message_positions p SET primary_execution=""" + primary_execution("NEW.message_id","trace") + """
        WHERE p.sequence_key=trace AND p.message_id=NEW.message_id
          AND p.source_kind='segment' AND p.segment_type='input'
        RETURNING ordinal
    ) SELECT min(ordinal) INTO earliest FROM changed;
    IF earliest IS NOT NULL THEN
        PERFORM project_chat_placement(trace,earliest,ARRAY[]::text[]);
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER project_primary_chat_input AFTER INSERT ON execution_inputs
FOR EACH ROW WHEN (NEW.role='primary') EXECUTE FUNCTION project_primary_chat_input();
"""
