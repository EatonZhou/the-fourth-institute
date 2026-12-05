"""Transient Resident Execution preparation and delivery progress.

Messages belong to the Mailbox and completed execution facts to Agent storage.
"""
from __future__ import annotations

import json
from copy import deepcopy

from management_common.terminal_status import TERMINAL_STATUSES as TERMINAL
from management_common.json_columns import json_text
from management_common.location_records import located_record


COLUMNS = ("resident_id", "revision", "execution_id", "input_message_id", "event_cursor", "preparation_json", "progress_json")
PREPARATION = frozenset({
    "execution_constraints",
    "input_message", "raw_message",
    "effective_message", "actual_sent_prompt", "prompt_cwd", "context_refs", "input_media",
    "enqueued_at", "additional_skills", "runtime_context", "allow_subagents",
    "agent_data_fork", "compact_session_id", "initialization_recovery", "initial_compaction_operation_id",
    "credits_authorization", "credits_preparation_policy",
    "compact_scope_label", "fork_context_input", "business_ref", "mailbox_members",
    "prompt_builder_version", "prompt_built_at",
    "authorization_prompt", "filesystem_scope",
    "bootstrap_session", "working_directory", "retry_of_execution_id",
})
PROGRESS = frozenset({
    "mailbox_held", "execution_continuation", "continuation_wait_started_at", "continuation_process_wait_at",
    "actor", "activation_policy", "operation",
    "execution_acknowledged", "submitted_at", "intake_admitted_at", "continuation_id", "continuation_started_at", "started_at",
    "dispatched_at", "updated_at", "finished_at", "outcome", "error", "runtime_error",
    "execution_terminal_status", "stop_requested_at", "stop_requested_by", "stopped_at", "stopped_by",
    "completion_applied_at", "completion_applied_execution_id", "failure_message_id",
    "failure_message_persisted_at", "conversation_projection_intents", "conversation_projection_error",
    "conversation_projection_quarantine", "pending_active_turn_inputs", "pending_active_turn_settings",
    "send_now_inputs", "previous_execution_failure", "finalization_retry",
    "project_creation_applied_at", "project_creation_applied_execution_id",
})
DERIVED = frozenset({"schema", "schema_version", "resident_id", "lineage_id", "backend", "folder_schema",
                     "execution_request", "request_admitted", "intake_state", "message", "queue", "status", "queue_reason"})
IDENTITY = frozenset({"execution_id", "user_message_id", "execution_event_cursor"})
EXECUTION_PREPARATION = frozenset({"execution_request", "execution_continuation",
                              "authorization_prompt", "filesystem_scope", "fork_context_input",
                              "credits_authorization", "credits_preparation_policy"})
QUEUE_INPUT_FIELDS = (PREPARATION - EXECUTION_PREPARATION) | frozenset({
    "user_message_id", "actor", "activation_policy", "operation", "message", "mailbox_held",
})
RECOVERY_INDEXES = {
    "resident_failed_execution_idx": "ON resident_execution_work(resident_id) WHERE progress_json->>'outcome'='failed'",
}


def queue_input(value):
    """Immutable input preparation shared by queue promotion and requeue."""
    return {key: deepcopy(value[key]) for key in QUEUE_INPUT_FIELDS if key in value}


def encode(value):
    return json_text(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def create_schema(connection):
    connection.execute('CREATE SEQUENCE resident_execution_revision')
    connection.execute("""CREATE TABLE resident_execution_work (
        resident_id TEXT PRIMARY KEY REFERENCES residents(resident_id) ON DELETE CASCADE, revision BIGINT NOT NULL,
        execution_id TEXT NOT NULL UNIQUE, input_message_id TEXT NOT NULL,
        event_cursor BIGINT NOT NULL, preparation_json JSONB NOT NULL, progress_json JSONB NOT NULL,
        CONSTRAINT resident_work_no_request_copy CHECK (NOT (preparation_json ? 'execution_request')))""")

    for name, definition in RECOVERY_INDEXES.items():
        connection.execute(f"CREATE INDEX {name} {definition}")


def pack(value):
    unknown = set(value) - PREPARATION - PROGRESS - DERIVED - IDENTITY
    if unknown:
        raise ValueError('Unknown Resident execution fields: ' + ', '.join(sorted(unknown)))
    preparation = {key: deepcopy(value[key]) for key in PREPARATION if key in value}
    progress = {key: deepcopy(value[key]) for key in PROGRESS if key in value}
    # An admitted input is not a sent prompt. Preserve its message as the
    # effective input until execution prepares the actual provider prompt.
    if 'actual_sent_prompt' not in preparation and 'effective_message' not in preparation and value.get('message'):
        preparation['effective_message'] = value['message']
    request = value.get('execution_request') or {}
    if preparation.get('actual_sent_prompt') == request.get('prompt'):
        preparation.pop('actual_sent_prompt', None)
    if preparation.get('effective_message') == (preparation.get('actual_sent_prompt') or request.get('prompt')):
        preparation.pop('effective_message', None)
    return (str(value.get('execution_id') or ''), str(value.get('user_message_id') or ''),
            int(value.get('execution_event_cursor') or 0), encode(preparation), encode(progress))


def unpack(row, *, content=True):
    value = {key: value for key, value in located_record(row['progress_json']).items() if key in PROGRESS}
    if content:
        value.update({key: value for key, value in located_record(row['preparation_json']).items() if key in PREPARATION})
        if row['request_json']:
            value['execution_request'] = located_record(row['request_json'])
            value['request_admitted'] = row['request_status'] != 'preparing'
        prompt = value.get('actual_sent_prompt') or (value.get('execution_request') or {}).get('prompt')
        if prompt is not None:
            value['message'] = value['actual_sent_prompt'] = prompt
            value.setdefault('effective_message', prompt)
        else:
            value['message'] = value.get('effective_message') or value.get('raw_message') or ''
    if row['input_message_id']:
        value['user_message_id'] = row['input_message_id']
    if row['execution_id']:
        value['execution_id'] = row['execution_id']
    if row['event_cursor']:
        value['execution_event_cursor'] = row['event_cursor']
    return value


def pending(value):
    return bool(value.get('execution_id')) and (
        (value.get('operation') == 'context_fork_create' and value.get('outcome') in {'failed', 'cancelled'})
        or not (value.get('outcome') in TERMINAL or value.get('finished_at'))
        or (value.get('submitted_at') and not value.get('execution_acknowledged'))
        or any(value.get(key) for key in ('conversation_projection_intents', 'pending_active_turn_inputs', 'pending_active_turn_settings'))
    )


def read(connection, resident_ids, *, content=True, ordering=False):
    fields = 't.*' if content else ','.join('t.' + key for key in COLUMNS if key != 'preparation_json')
    if ordering:
        fields += ",t.preparation_json->>'enqueued_at' AS enqueued_at,t.preparation_json->>'prompt_built_at' AS prompt_built_at"
    request_join = ""
    if content:
        from management_portal.execution.transaction_facts import resident_request_table
        request_join = (f"LEFT JOIN {resident_request_table()} q ON q.execution_id=t.execution_id "
                        "AND q.actor=t.progress_json->>'actor' AND q.request_json->>'agent_id'=t.resident_id ")
        fields += ",q.request_json,q.status AS request_status"
    rows = connection.execute(
        f'SELECT {fields},r.backend,r.intake_open,n.lineage_id FROM resident_execution_work t '
        'JOIN residents r USING(resident_id) LEFT JOIN lineage_nodes n ON n.node_id=t.resident_id '
        f'{request_join}WHERE t.resident_id=ANY(%s)', (list(resident_ids),),
    ).fetchall()
    result = {}
    for row in rows:
        value = unpack(row, content=content)
        if ordering:
            value.update({key: row[key] for key in ("enqueued_at", "prompt_built_at") if row[key]})
        value.update(schema='tfi.resident-execution.v1', schema_version=1, resident_id=row['resident_id'],
                     lineage_id=row['lineage_id'] or '', backend=row['backend'] or '', folder_schema='lineage-folder-v3',
                     intake_state='closed' if row['intake_open'] is False else 'open')
        result[row['resident_id']] = (int(row['revision']), value)
    return result


def receipt(value):
    return {key: deepcopy(item) for key,item in value.items()
            if key in PROGRESS | IDENTITY | {'actor','operation','activation_policy','business_ref'}}


def put(connection, resident_id, revision, value):
    from ..workflow.scheduled_changes import notify_resident
    values = pack(value)
    row = connection.execute('SELECT * FROM resident_execution_work WHERE resident_id=%s', (resident_id,)).fetchone()
    if row is None:
        connection.execute('INSERT INTO resident_execution_work VALUES (%s,%s,%s,%s,%s,%s,%s)', (resident_id,revision,*values))
        notify_resident(connection, resident_id)
        return
    # Event polling writes the cursor and small progress only. An unchanged
    # prompt/request never travels through UPDATE or gets re-toasted.
    changes = {column: item for column,item in zip(COLUMNS[2:],values) if row[column] != (json.loads(item) if column.endswith('_json') else item)}
    changes['revision'] = revision
    connection.execute('UPDATE resident_execution_work SET '+','.join(f'{column}=%s' for column in changes)+' WHERE resident_id=%s', (*changes.values(),resident_id))
    if changes.keys() - {"revision", "event_cursor"}:
        notify_resident(connection, resident_id)
