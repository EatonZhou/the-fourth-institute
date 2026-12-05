"""Execution-owned facts used inside another owner's PostgreSQL statement or transaction.

The composable projections let the planner join filtered Agent facts to Lineage
rows in the same snapshot. Callers cannot select message bodies or mutate these
projections. Locking operations retain the caller's connection through commit.
"""
from __future__ import annotations

from management_common.portal.database import _database_schema


def current_execution_facts():
    from .agent_data.current_execution import COLUMNS
    fields = ", ".join(f"current_{name} AS {name}" for name, _ in COLUMNS)
    return f'(SELECT agent_id,{fields} FROM "{_database_schema("agent")}".agents WHERE current_execution_id IS NOT NULL)'


def execution_facts():
    schema = _database_schema("agent")
    return (f'(SELECT execution_id, agent_id, status, actor_ref, created_at, started_at, '
            f'finished_at, final_message_id FROM "{schema}".executions)')


def execution_owner_state(execution_id):
    """Durable owner and outcome, including executions retired by the scheduler."""
    from management_common.portal.database import portal_database

    with portal_database(schema="agent").read() as connection:
        row = connection.execute(
            f"SELECT agent_id, status FROM {execution_facts()} WHERE execution_id=%s",
            (execution_id,),
        ).fetchone()
    return {"agent_id": row["agent_id"], "status": row["status"]} if row else {}


def message_business_refs():
    """Placed messages and their owning Resident, for exact business-reference reads."""
    schema = _database_schema("agent")
    return f"""(SELECT a.agent_id AS resident_id, p.message_id, p.business_ref, p.created_at
                 FROM "{schema}".chat_positions p
                 JOIN "{schema}".agent_trace_ids a ON a.trace_sequence_id=p.sequence_id
                WHERE p.business_ref IS NOT NULL AND p.message_id IS NOT NULL
                 )"""


def input_facts():
    schema = _database_schema("agent")
    return f'(SELECT execution_id, message_id, role FROM "{schema}".execution_inputs)'


def continuable_turns():
    schema = _database_schema("agent")
    return f"""(SELECT execution_id, agent_id FROM "{schema}".executions
                WHERE provider_turn_ended->'data'->'can_continue'='true'::jsonb)"""


def retry_facts():
    schema = _database_schema("agent")
    return f"""(SELECT execution_id,NULL::text AS message_id,input_retry->'data'->>'predecessor_execution_id' AS predecessor
                FROM "{schema}".executions WHERE input_retry IS NOT NULL UNION ALL
                SELECT execution_id,message_id,input_retry_member->'data'->>'predecessor_execution_id'
                FROM "{schema}".execution_inputs WHERE input_retry_member IS NOT NULL)"""


def continuation_facts():
    schema = _database_schema("agent")
    return f"""(SELECT execution_id,execution_continuation->'data'->>'predecessor_execution_id' AS predecessor_execution_id
                FROM "{schema}".executions WHERE execution_continuation IS NOT NULL)"""


def handoff_facts():
    schema = _database_schema("agent")
    return f'(SELECT execution_id FROM "{schema}".executions WHERE execution_handoff IS NOT NULL)'


def lock_execution_status(connection, execution_id):
    """Fence the running execution until its scoped credential has been issued."""
    schema = _database_schema("agent")
    return connection.execute(
        f'SELECT agent_id,status FROM "{schema}".executions WHERE execution_id=%s FOR SHARE',
        (execution_id,),
    ).fetchone()


def has_chat_occurrence(connection, message_id):
    from management_portal.execution.conversation_projection import CHAT_PREDICATE

    schema = _database_schema("agent")
    if connection.execute("SELECT to_regclass(%s) AS table_name", (f'"{schema}".segments',)).fetchone()["table_name"] is None:
        return False
    return connection.execute(f"""
        SELECT 1 FROM "{schema}".segments WHERE {CHAT_PREDICATE}
        AND metadata_json #>> '{{message,message_id}}'=%s LIMIT 1
    """, (message_id,)).fetchone() is not None


def admitted_inputs(connection, execution_id):
    return connection.execute(
        f"SELECT message_id,role FROM {input_facts()} i WHERE execution_id=%s", (execution_id,),
    ).fetchall()


def appended_input_sources(connection, caller, execution_id):
    """Only inputs whose owner recorded confirmed Provider delivery qualify."""
    prefix = '"' + _database_schema("agent") + '".'
    return connection.execute(
        f"SELECT source.segment_id,source.metadata_json FROM {prefix}segments delivered "
        f"JOIN {prefix}segment_relation_ids relation ON relation.target_segment_id=delivered.segment_id "
        f"JOIN {prefix}segments source ON source.segment_id=relation.source_segment_id "
        "WHERE delivered.execution_id=%s AND delivered.created_by_agent_id=%s "
        "AND delivered.metadata_json->>'kind'='appended_provider_input' "
        "AND relation.operation_type='provider_input.append' "
        "AND source.created_by_agent_id=%s", (execution_id, caller, caller),
    ).fetchall()


def install_input_binding_port(connection):
    """Publish Execution's SQL commands for use inside the input owner's transaction.

    Only open inputs have a grant. A Worker holds its row lock through the binding
    write, so revoking the grant and deleting the binding also fence late writers.
    """
    schema = '"' + _database_schema("agent") + '"'
    connection.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
    connection.execute(f'''CREATE OR REPLACE FUNCTION {schema}.open_input_binding(resident text, message text)
        RETURNS void LANGUAGE plpgsql AS $body$
        BEGIN
            INSERT INTO {schema}.agent_operations(operation_id,kind,agent_id,created_at,data_json)
            VALUES ('open_binding:input:' || resident || ':' || message, 'open_input_binding', resident, now(), '{{}}')
            ON CONFLICT (operation_id) DO NOTHING;
        END $body$''')
    connection.execute(f'''CREATE OR REPLACE FUNCTION {schema}.end_input_binding(resident text, message text)
        RETURNS void LANGUAGE plpgsql AS $body$
        DECLARE binding text := 'input:' || resident || ':' || message;
        BEGIN
            DELETE FROM {schema}.agent_operations WHERE operation_id='open_binding:' || binding
                AND kind='open_input_binding';
            DELETE FROM {schema}.provider_bindings WHERE binding_id=binding;
        END $body$''')
    return schema


def resident_request_table():
    """Execution-owned requests keyed by their immutable reservation and submitting actor."""
    return f'"{_database_schema("execution_runtime")}".executions'
