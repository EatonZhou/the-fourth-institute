"""Execution-owned facts used inside another owner's PostgreSQL statement or transaction.

The composable projections let the planner join filtered Agent facts to Lineage
rows in the same snapshot. Callers cannot select message bodies or mutate these
projections. Locking operations retain the caller's connection through commit.
"""
from __future__ import annotations

from contextlib import contextmanager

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


def _current_traces(connection, agent_ids):
    from .agent_data.data_chat import ChatReads
    from .chat import position_index

    traces, behind = ChatReads.trace_revisions_in(connection, agent_ids)
    for trace in sorted(behind):
        position_index.bring_current(connection, trace)
    return traces


class InputFacts:
    """Read original input envelopes and admission facts on the current admission or retry transaction."""

    def __init__(self, connection):
        from management_common.portal.database import portal_database
        from .agent_data.data_chat import ChatReads
        self.connection = connection
        self.chat = ChatReads(portal_database(schema="agent"))
        self._rounds = {}
        self._shown = {}

    @contextmanager
    def _chat(self):
        from .execution_lifecycle import _agent_transaction
        with _agent_transaction(self.connection) as agent, self.chat.database.using_connection(agent):
            yield self.chat

    def has_message(self, resident_id, mid):
        return bool(self._read_message(resident_id, mid, include_sources=True))

    def segment(self, segment_id: str):
        """Read the immutable input segment on the caller's transaction, without an execution RPC."""
        from .agent_data.data_segments import read_segment
        from .execution_lifecycle import _agent_transaction
        with _agent_transaction(self.connection) as agent:
            return read_segment(agent, segment_id)

    def _read_message(self, resident_id, mid, *, include_sources=False):
        row = self.chat.admission_member_in(self.connection, resident_id, mid, include_sources=include_sources)
        if row is None or not (row["behind"] or row["segment_id"] or row["possible_source"]):
            return None
        with self._chat() as chat:
            if row["behind"]:
                message = chat.chat_message(resident_id, mid)
                if message or not include_sources:
                    return message
            elif row["segment_id"]:
                return chat.messages_from_rows([row])[0]
            return chat.group_source_message(resident_id, mid)

    def chat_message(self, resident_id, mid):
        key = resident_id, mid
        if key not in self._shown:
            self._shown[key] = self._read_message(*key)
        return self._shown[key]

    def group_source_message(self, resident_id, mid):
        with self._chat() as chat:
            return chat.group_source_message(resident_id, mid)

    def chat_message_ancestors(self, segment_id, mid):
        with self._chat() as chat:
            return chat.chat_message_ancestors(segment_id, mid)

    def execution(self, execution_id):
        from .agent_data.data_executions import execution_with_inputs_in

        if execution_id not in self._rounds:
            self._rounds[execution_id] = execution_with_inputs_in(
                self.connection, execution_id, prefix=f'"{self.chat.database.schema}".',
            )
        return self._rounds[execution_id]

    def latest_input_execution(self, agent_id, message_id):
        from .execution_lifecycle import _agent_transaction
        from .execution_inputs import latest_in

        with _agent_transaction(self.connection) as agent:
            return latest_in(agent, agent_id, message_id)


def pending_tool_slots(connection, requests):
    """Reconcile only interactive calls on the selected messages, within the caller's transaction."""
    from management_common.provider.interactions import interactive_calls, request_status, resolve_tool_statuses
    from .agent_data.data_chat import ChatReads, POSITION_METADATA, chat_floors
    from .agent_data.data_segments import interactive_tool_facts_in
    from .agent_data.record_values import in_batches
    from .execution_lifecycle import _agent_transaction

    with _agent_transaction(connection) as agent:
        traces = _current_traces(agent, sorted({rid for rid, _ in requests}))
        floors = chat_floors(agent, traces.values())
        calls = []
        selected = [(rid, mid, traces[rid]) for rid, mid in requests if rid in traces]
        for chunk in in_batches(selected):
            fields = f"position.message_id, position.ordinal, ({POSITION_METADATA})->'message' AS message"
            for row in ChatReads.selected_rows_in(agent, chunk, fields):
                rid, message = row["requested_owner"], row["message"] or {}
                if row["ordinal"] <= floors.get(traces[rid], 0) or message.get("role") != "agent":
                    continue
                calls.extend((rid, row["message_id"], part) for part in interactive_calls(message.get("parts")))
        resolve_tool_statuses(((rid, part) for rid, _, part in calls),
                              lambda ids, executions: interactive_tool_facts_in(agent, ids, executions))
        return {(rid, mid, part["result_segment_id"]) for rid, mid, part in calls
                if request_status(part) == "pending" and part.get("result_segment_id")}


def chat_delivery(connection, agent_id, message_ids, *, settlement=False):
    """Conversation event addresses and, at settlement, the same final choices as Chat.

    Borrow the writer's physical transaction. No RPC, second checkout, body or
    process cache participates in the decision to raise a durable alert.
    """
    from .execution_lifecycle import _agent_transaction
    from .agent_data.data_chat_activity import delivery_headers_in
    from .agent_data.data_chat_replies import ChatReplies

    with _agent_transaction(connection) as agent:
        traces = _current_traces(agent, [agent_id])
        finals = {}
        if settlement:
            finals = ChatReplies.final_replies_in(agent, traces, {agent_id: message_ids}).get(agent_id, {})
        replies = {mid for pair in finals.values() for mid in pair if mid}
        shown, grouped = delivery_headers_in(agent, agent_id, traces.get(agent_id), message_ids, replies)
        return finals, shown, grouped


def chat_final_replies_many(connection, requests):
    """Resolve a replay without leaving an already open write transaction."""
    from .execution_lifecycle import _agent_transaction
    from .agent_data.data_chat_replies import ChatReplies

    with _agent_transaction(connection) as agent:
        return ChatReplies.final_replies_in(agent, _current_traces(agent, list(requests)), requests)


def input_work_states(connection, agent_id, message_ids):
    """A nested input command must not wait on its own uncommitted work."""
    from .execution_lifecycle import _agent_transaction
    from .input.work_projection import _read_work_in

    with _agent_transaction(connection) as agent:
        trace = _current_traces(agent, [agent_id]).get(agent_id, "")
        return _read_work_in(agent, agent_id, message_ids, trace=trace)


def execution_input_work_states(connection, agent_id, execution_id):
    """Resolve work while the owner of the ordered event holds its transaction."""
    from .input.work_projection import execution_input_work_states_in

    return execution_input_work_states_in(connection, agent_id, execution_id)


def has_input_execution(connection, agent_id: str, message_id: str) -> bool:
    """Any admission, including a finished or superseded execution, rules out a lost input."""
    return connection.execute(
        f"SELECT 1 FROM {execution_facts()} e JOIN {input_facts()} i USING (execution_id) "
        "WHERE e.agent_id=%s AND i.message_id=%s LIMIT 1", (agent_id, message_id),
    ).fetchone() is not None


def input_facts():
    schema = _database_schema("agent")
    return f'(SELECT execution_id, message_id, role FROM "{schema}".execution_inputs)'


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


def input_work_facts():
    """Only facts that can change a live input after reservation.

    Reservations are fixed at submission. Delivery references are append-only
    and unique per Execution, so their cardinality is a lossless change signal.
    """
    schema = _database_schema("agent")
    return f"""(SELECT execution_id,agent_id,status,started_at,finished_at,provider_turn_id,
                       cardinality(appended_segment_keys) AS deliveries
                FROM "{schema}".executions)"""


def appended_input_sources(connection, caller, execution_id):
    """Only inputs whose owner recorded confirmed Provider delivery qualify."""
    prefix = '"' + _database_schema("agent") + '".'
    return connection.execute(
        f"SELECT source.segment_id,source.metadata_json FROM {prefix}executions e "
        "CROSS JOIN LATERAL unnest(e.appended_segment_keys) AS a(segment_key) "
        f"JOIN {prefix}segments delivered ON delivered.segment_key=a.segment_key "
        "AND delivered.execution_id=e.execution_id "
        f"JOIN {prefix}segment_relations relation ON relation.target_segment_key=delivered.segment_key "
        f"JOIN {prefix}segments source ON source.segment_key=relation.source_segment_key "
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
