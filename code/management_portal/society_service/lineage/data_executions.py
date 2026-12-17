"""Each Resident's current execution: its Job, queue and release work."""
from __future__ import annotations

from collections.abc import Iterable
from copy import deepcopy
from typing import Any

from management_common.terminal_status import TERMINAL_STATUSES, TERMINAL_STATUS_SQL
from management_common.database.time import iso_time
from management_portal.execution import execution_lifecycle, transaction_facts
from management_common.json_columns import json_text
from management_common.location_records import located_record
from . import data_mailbox as lineage_data_mailbox; from ..resident import delivery_storage as resident_delivery_storage, execution_storage as resident_execution_storage
from ..domain_ports import resident_domain_port
from .data_columns import now_iso_millis


def _with_queues(connection: Any, states: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    queues = lineage_data_mailbox.mailbox_queues(connection, list(states)) if states else {}
    # A closed intake may have a Mailbox before it has any execution row.
    parked = [rid for rid in queues if not states[rid]]
    if parked:
        for row in connection.execute("SELECT resident_id,intake_open FROM residents WHERE resident_id=ANY(%s)",
                                      (parked,)):
            states[row["resident_id"]]["intake_state"] = "open" if row["intake_open"] else "closed"
    for resident_id, state in states.items():
        if state or resident_id in queues:
            state["queue"] = queues.get(resident_id, [])
    return states


class ResidentExecutions:
    """Reads and writes of Resident execution records."""

    def __init__(self, database: Any) -> None:
        self.database = database

    def resident_execution_records(self, resident_ids, *, content=True):
        requested = list(dict.fromkeys(resident_ids))
        with self.database.read_transaction() as connection:
            values = resident_execution_storage.read(connection, requested, content=content, ordering=not content) if requested else {}
            states = {rid: values.get(rid,(0,{}))[1] for rid in requested}
            return _with_queues(connection, states) if content else states

    def resident_execution_record_with_revision(self, resident_id):
        with self.database.read_transaction() as connection:
            revision,state = resident_execution_storage.read(connection,[resident_id]).get(resident_id,(0,{}))
            _with_queues(connection,{resident_id:state})
        return {'revision':revision,'state':state}

    def turn_progress(self, resident_id):
        """One committed turn without joining the request or rebuilding the waiting list."""
        with self.database.read_current() as connection:
            return resident_execution_storage.read(connection, [resident_id], content=False).get(resident_id, (0, {}))[1]

    def publication_state(self, resident_id):
        """Observe progress and waiting identities, without preparing any prompt or preview."""
        with self.database.read_transaction() as connection:
            revision, state = resident_execution_storage.read(connection, [resident_id], content=False).get(
                resident_id, (0, {}),
            )
            waiting = connection.execute("""
                SELECT message_id FROM resident_mailbox
                WHERE resident_id=%s AND place='queue' ORDER BY position
            """, (resident_id,)).fetchall()
            if waiting or state:
                state["queue"] = [{"user_message_id": row["message_id"]} for row in waiting]
        return {"revision": revision, "state": state}

    def queue_publication(self, resident_id):
        """Read waiting and receiving inputs with their revision, without the active prompt."""
        with self.database.read_transaction() as connection:
            revision, state = resident_execution_storage.read(connection, [resident_id], content=False).get(
                resident_id, (0, {}),
            )
            _with_queues(connection, {resident_id: state})
        return {"revision": revision, "state": state}

    def resident_execution_control(self, resident_id):
        from ..runtime_read_models import execution_control_state
        observed = self.queue_publication(resident_id)
        observed["state"] = execution_control_state(observed["state"])
        return observed

    def resident_execution_revision(self, resident_id):
        with self.database.read_current() as connection:
            row = connection.execute('SELECT revision FROM resident_execution_work WHERE resident_id=%s',(resident_id,)).fetchone()
        return int(row['revision']) if row else 0

    def input_execution_diagnostics(self, resident_id, message_id, execution_id):
        """Exact-input submission receipts, without loading preparation or queue bodies."""
        from datetime import datetime
        from ..resident.lifecycle import TASK_KINDS, table

        with self.database.read_current() as connection:
            row = connection.execute(
                "SELECT jsonb_build_object("
                "'submitted_at',progress_json->>'submitted_at',"
                "'dispatched_at',progress_json->>'dispatched_at',"
                "'started_at',progress_json->>'started_at',"
                "'finished_at',progress_json->>'finished_at',"
                "'updated_at',progress_json->>'updated_at',"
                "'completion_applied_at',progress_json->>'completion_applied_at') AS times,"
                "progress_json->>'outcome' AS outcome,"
                "progress_json->>'execution_terminal_status' AS terminal_status,"
                "progress_json->'execution_acknowledged' AS acknowledged,"
                "length(progress_json->>'stop_requested_at')>0 AS stop_requested,"
                "q.request_json ? 'execution_id' AS request_persisted,"
                "q.request_json->>'execution_id'=w.execution_id AS request_matches_execution,"
                "progress_json->>'activation_policy' AS activation_policy,"
                "length(progress_json->>'intake_admitted_at')>0 AS intake_admitted,"
                "(SELECT r.registration_state='ready' FROM residents r WHERE r.resident_id=w.resident_id) AS registration_ready,"
                "(SELECT r.intake_open FROM residents r WHERE r.resident_id=w.resident_id) AS intake_open,"
                "l.kind IS NOT NULL AS lifecycle_pending,"
                 "l.progress->'steps'->((l.progress->>'next_step')::int)->>'kind' AS lifecycle_step "
                "FROM resident_execution_work w "
                f"LEFT JOIN {transaction_facts.resident_request_table()} q ON q.execution_id=w.execution_id "
                "AND q.actor=w.progress_json->>'actor' AND q.request_json->>'agent_id'=w.resident_id "
                f"LEFT JOIN {table()} l ON l.subject=w.resident_id "
                "AND l.kind=ANY(%s) AND l.state NOT IN ('succeeded','cancelled') "
                "WHERE w.resident_id=%s AND w.input_message_id=%s AND w.execution_id=%s",
                (list(TASK_KINDS), resident_id, message_id, execution_id),
            ).fetchone()
        if row is None:
            return {"current_job_matches": False}
        times = {}
        for key, value in row['times'].items():
            try:
                parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
                times[key] = parsed.isoformat() if parsed.tzinfo else 'unknown'
            except (AttributeError, ValueError, TypeError):
                times[key] = 'unknown'
        return {
            "current_job_matches": True, **times,
            "activation_policy": (row['activation_policy'] if row['activation_policy'] in
                                  ('enqueue_and_trigger', 'inject_active_turn', 'attach_to_next') else
                                  'default' if not row['activation_policy'] else 'unsupported'),
            "lifecycle_step": (row['lifecycle_step'] if row['lifecycle_step'] in
                               ('session_restart', 'execution_ack') else
                               'other' if row['lifecycle_pending'] else 'none'),
            "outcome": row['outcome'] if row['outcome'] in TERMINAL_STATUSES else 'unknown',
            "terminal_status": row['terminal_status'] if row['terminal_status'] in TERMINAL_STATUSES else 'unknown',
            **{key: row[key] if type(row[key]) is bool else 'unknown' for key in (
                'acknowledged', 'stop_requested', 'request_persisted', 'request_matches_execution',
                'registration_ready', 'intake_open', 'intake_admitted', 'lifecycle_pending')},
        }

    def request_resident_execution_stop(self, resident_id, execution_id, message_id, actor, now):
        """Commit exact-input control without loading prompt, Workspace or Conversation.

        The parent Resident row is the same serialization boundary as normal Job
        writes. Their merge rule preserves this intent on stale progress writes.
        """
        def write(connection):
            resident = connection.execute(
                'SELECT resident_id FROM residents WHERE resident_id=%s FOR UPDATE',
                (resident_id,),
            ).fetchone()
            if resident is None:
                raise KeyError("resident not found")
            row = connection.execute(
                'SELECT execution_id,input_message_id,progress_json FROM resident_execution_work WHERE resident_id=%s FOR UPDATE',
                (resident_id,),
            ).fetchone()
            if row is None or row['execution_id'] != execution_id or row['input_message_id'] != message_id:
                raise ValueError("message is not the active Resident input")
            progress = located_record(row['progress_json'])
            if progress.get('outcome') in resident_execution_storage.TERMINAL or progress.get('finished_at'):
                return False
            progress.setdefault('stop_requested_at', now)
            progress.setdefault('stop_requested_by', actor)
            progress['updated_at'] = now
            revision = int(connection.execute("SELECT nextval('resident_execution_revision')").fetchone()[0])
            connection.execute(
                'UPDATE resident_execution_work SET progress_json=%s,revision=%s WHERE resident_id=%s',
                (resident_execution_storage.encode(progress),revision,resident_id),
            )
            resident_delivery_storage.enqueue_state(connection, resident_id, revision, actor)
            return True
        return self.database.write(write)

    @staticmethod
    def _input_observation():
        # A peer can commit a delivery or a native question without sending
        # this process a transient event. Observe only the durable dependencies.
        from ..user_pending_question_storage import TABLE
        return f"""
            (SELECT jsonb_build_array(e.status,e.started_at,e.finished_at,e.provider_turn_id,e.deliveries)
             FROM {transaction_facts.input_work_facts()} e
             WHERE e.execution_id=t.execution_id AND e.agent_id=t.resident_id) AS work,
            COALESCE(t.progress_json->'send_now_inputs' <> '[]'::jsonb, false) AS pending,
            EXISTS (SELECT FROM {TABLE} q WHERE q.source_resident_id=t.resident_id
                    AND q.execution_id=t.execution_id AND q.execution_id<>'') AS questions"""

    def advance_resident_execution_cursor(self, resident_id, execution_id, cursor):
        # Return the inputs to the observer with the checkpoint it already
        # writes. Ordinary progress needs no second trip or Conversation lock.
        return self.database.write(lambda connection: connection.execute(
            "UPDATE resident_execution_work AS t SET event_cursor=%s,revision=nextval('resident_execution_revision') "
            "WHERE resident_id=%s AND execution_id=%s AND event_cursor < %s "
            f"RETURNING {self._input_observation()}",
            (cursor, resident_id, execution_id, cursor),
        ).fetchone())

    def observe_execution_inputs(self, resident_id, execution_id):
        """Initial, quiet, replayed or terminal snapshot without cursor advance."""
        with self.database.read() as connection:
            return connection.execute(
                f"""SELECT {self._input_observation()} FROM (
                        SELECT resident_id,execution_id,progress_json
                        FROM (VALUES (%s::text,%s::text)) target(resident_id,execution_id)
                        LEFT JOIN resident_execution_work USING(resident_id,execution_id)
                    ) t""",
                (resident_id, execution_id),
            ).fetchone()

    def queue_target(self, resident_id, message_id):
        """Only fresh inputs behind an active execution may skip the full ownership check."""
        from management_common.execution.resident_work import is_active
        from ..resident.execution_inputs import input_items

        with self.database.read_current() as connection:
            row = connection.execute("""
                SELECT execution_id, input_message_id, progress_json, event_cursor
                FROM resident_execution_work WHERE resident_id=%s
                  AND NOT EXISTS (SELECT 1 FROM resident_mailbox WHERE resident_id=%s AND message_id=%s)
                  AND NOT EXISTS (SELECT 1 FROM conversation_input_states WHERE resident_id=%s AND message_id=%s)
                  AND NOT preparation_json ? 'mailbox_members'
            """, (resident_id, resident_id, message_id, resident_id, message_id)).fetchone()
            if not row:
                return None
            work = resident_execution_storage.unpack(row, content=False)
            if not is_active(work) or any(i.get("user_message_id") == message_id for i in input_items(work)):
                return None
            # The admission transaction checks the trace, including consumed groups.
            return work

    def append_waiting_input(self, connection, resident_id, execution_id, item, message):
        from management_common.execution.resident_work import is_active
        # The activity stamp locks the Resident before the work row, as
        # required by whole-queue edits. The following insert gets a fresh
        # statement snapshot, so it sees the tail of any earlier lock holder.
        from management_common.postgres.database import statement_batch

        with statement_batch(connection):
            advance = connection.execute("""
                WITH touched AS (
                    UPDATE residents SET updated_at=%s WHERE resident_id=%s RETURNING resident_id
                ), advanced AS (
                    UPDATE resident_execution_work AS work
                    SET revision=nextval('resident_execution_revision'),
                        progress_json=jsonb_set(progress_json, '{updated_at}', to_jsonb(%s::text))
                    FROM touched WHERE work.resident_id=touched.resident_id AND work.execution_id=%s
                    RETURNING work.execution_id, work.revision, work.progress_json->>'actor' AS actor,
                              work.progress_json->>'outcome' AS outcome, work.progress_json->>'finished_at' AS finished_at
                )
                SELECT advanced.* FROM touched LEFT JOIN advanced ON true
            """, (item["enqueued_at"], resident_id, item["enqueued_at"], execution_id))
            inserted = lineage_data_mailbox.append_waiting_input(connection, resident_id, item, message)
        row = advance.fetchone()
        if not row:
            raise KeyError(resident_id)
        if not row["execution_id"] or not is_active(dict(row)):
            raise ValueError("Current execution changed during admission")
        if not inserted.fetchone():
            raise ValueError("Input ownership changed during admission")
        resident_delivery_storage.enqueue(connection, resident_id, item["user_message_id"],
                                          row["revision"], row["actor"] or "", fresh=True)

    def put_resident_execution_record(self, resident_id, value, *, return_state=False, delivery_message_id=""):
        payload = deepcopy(dict(value))
        queue = payload.pop('queue', [])
        def write(connection):
            resident = connection.execute('SELECT r.resident_id,r.backend,r.backend_route_id FROM residents r WHERE r.resident_id=%s FOR UPDATE OF r', (resident_id,)).fetchone()
            if resident is None:
                raise KeyError(resident_id)
            revision,previous = resident_execution_storage.read(connection,[resident_id]).get(resident_id,(0,{}))
            continuation = payload.get("execution_continuation")
            replacing = bool(continuation and previous.get("execution_id") != payload.get("execution_id"))
            if replacing and (previous.get("execution_id") != continuation.get("predecessor_execution_id")
                              or previous.get("user_message_id") != payload.get("user_message_id")
                              or previous.get("stop_requested_at")):
                raise ValueError("Resident input or predecessor changed before continuation")
            if payload.get("execution_id"):
                from ..resident import backend as resident_backend
                execution_lifecycle.reserve(connection, execution_id=payload["execution_id"], agent_id=resident_id,
                    actor=str(payload.get("actor") or ""), provider=resident_backend.execution_provider(dict(resident)),
                    created_at=now_iso_millis() if replacing else str(payload.get("enqueued_at") or payload.get("started_at") or now_iso_millis()))
                prepared = payload.get("execution_request")
                if prepared and (payload["execution_id"] != previous.get("execution_id") or not previous.get("execution_request")):
                    execution_lifecycle.freeze_resident_request(connection, prepared, execution_id=payload["execution_id"],
                                                               agent_id=resident_id, actor=payload["actor"])
                if replacing:
                    from management_portal.execution.agent_data.data_executions import record_turn_continuation_in
                    from management_portal.execution.contracts import ExecutionRequest
                    with execution_lifecycle._agent_transaction(connection) as agent_connection:
                        record_turn_continuation_in(agent_connection, ExecutionRequest.from_payload(payload["execution_request"]),
                                                    at=now_iso_millis())
                resident_domain_port.record_execution_inputs(resident_id, payload, connection=connection)
            same_execution = previous.get('execution_id') and previous.get('execution_id') == payload.get('execution_id')
            same_input = previous.get('user_message_id') and previous.get('user_message_id') == payload.get('user_message_id')
            if (same_execution or same_input) and previous.get('intake_admitted_at'):
                # Progress-only writes cannot undo admission of the same input.
                payload['intake_admitted_at'] = previous['intake_admitted_at']
            if (same_execution or same_input) and previous.get('stop_requested_at'):
                payload['stop_requested_at'] = previous['stop_requested_at']
                if previous.get('stop_requested_by'):
                    payload['stop_requested_by'] = previous['stop_requested_by']
            # Only the finalizer updates its retry receipt. A stale progress
            # write must not reset the backoff or transfer it to another turn.
            payload.pop('finalization_retry', None)
            if same_execution:
                if previous.get('finalization_retry'):
                    payload['finalization_retry'] = previous['finalization_retry']
                if previous.get('execution_acknowledged'):
                    payload['execution_acknowledged'] = True
                payload['execution_event_cursor'] = max(int(previous.get('execution_event_cursor') or 0), int(payload.get('execution_event_cursor') or 0))
            from .. import terminal_outbox
            promoted_failure = payload.get("previous_execution_failure") or {}
            if not same_execution and previous.get("execution_id") and promoted_failure.get("execution_id") == previous["execution_id"]:
                terminal_outbox.enqueue_terminal(connection, resident_id, previous, "failed", promoted_failure["failed_at"])
            elif payload.get("outcome") == "failed" and (not same_execution or previous.get("outcome") != "failed"):
                terminal_outbox.enqueue_terminal(connection, resident_id, payload, "failed", payload.get("finished_at") or now_iso_millis())
            elif (payload.get("completion_applied_at") and payload.get("execution_id")
                  and (not same_execution or not previous.get("completion_applied_at"))):
                status = "cancelled" if payload.get("execution_terminal_status") == "cancelled" else "completed"
                terminal_outbox.enqueue_terminal(connection, resident_id, payload, status, payload["completion_applied_at"])
            from ..resident.execution_inputs import input_items
            if previous.get('execution_id') and not same_execution:
                previous_input = previous.get("user_message_id")
                input_retained = any(item.get("user_message_id") == previous_input
                                     for item in input_items({**payload, "queue": queue}))
                self._release_execution(connection, resident_id, previous, input_retained=input_retained)
            revision = int(connection.execute("SELECT nextval('resident_execution_revision')").fetchone()[0])
            if resident_execution_storage.pending(payload):
                resident_execution_storage.put(connection,resident_id,revision,payload)
            else:
                if payload.get('execution_id'):
                    self._release_execution(connection, resident_id, payload)
                connection.execute('DELETE FROM resident_execution_work WHERE resident_id=%s',(resident_id,))
            admitted = {item.get("user_message_id") for item in input_items(payload)}
            lineage_data_mailbox.sync_mailbox_queue(connection, resident_id, queue, admitted=admitted)
            if payload.get("execution_id") and not same_execution and resident_execution_storage.pending(payload):
                from .. import background_tasks as tasks
                tasks.store.enqueue(connection, kind=tasks.RESUME, task_id=payload["execution_id"], subject=resident_id,
                                    payload={"resident_id": resident_id})
            if delivery_message_id:
                resident_delivery_storage.enqueue(connection, resident_id, delivery_message_id, revision, str(payload.get("actor") or ""))
            return revision,{**deepcopy(payload),'queue':deepcopy(queue)}
        revision,committed = self.database.write(write)
        return (revision,committed) if return_state else revision

    def _release_execution(self, connection, resident_id, value, *, input_retained=False):
        identity = str(value.get('execution_id') or '')
        if not identity:
            return
        from ..terminal_outbox import enqueue_confirmation
        enqueue_confirmation(connection, resident_id, identity)
        if value.get("outcome") == "failed" and value.get("error") and value.get("user_message_id"):
            error = dict(value.get("runtime_error") or {"code": "execution_failed", "message": str(value["error"])})
            error["execution_id"] = identity
            connection.execute(
                "UPDATE conversation_input_states SET error_json=%s WHERE resident_id=%s AND message_id=%s "
                "AND state IN ('queued','running')",
                (json_text(error, ensure_ascii=False), resident_id, value["user_message_id"]),
            )
        if value.get("user_message_id") and value.get("outcome") in resident_execution_storage.TERMINAL:
            resident_delivery_storage.enqueue_terminal(connection, resident_id, value["user_message_id"], str(value.get("actor") or ""), confirm=True)
        status = value.get("outcome")
        # The Resident's submission timestamp can precede scheduler admission.
        # Check the durable admission while releasing its last work reference.
        if execution_lifecycle.finish_unsubmitted(
            connection, identity, status=status if status in resident_execution_storage.TERMINAL else "cancelled",
            finished_at=str(value.get("finished_at") or now_iso_millis()),
            error=str(value.get("error") or "") or None,
        ):
            # The reservation may end here without a Resident terminal callback.
            # Publish its original input after the replacement job is committed.
            message_id = value.get("user_message_id")
            if message_id and not input_retained and status not in resident_execution_storage.TERMINAL:
                resident_delivery_storage.enqueue_terminal(connection, resident_id, message_id,
                    str(value.get("actor") or ""), confirm=True)
            return
        if value.get('submitted_at') and not value.get('execution_acknowledged'):
            from .. import publication_tasks as tasks
            actor = str(value["actor"])
            tasks.stage(connection, tasks.RELEASE, identity,
                        {"execution_id": identity, "resident_id": resident_id, "actor": actor},
                        resident_id, actor)



    def terminal_input_receipts(self, inputs: Iterable[tuple[str,str]]) -> dict[tuple[str,str],dict[str,Any]]:
        pairs = list(dict.fromkeys(inputs))
        if not pairs:
            return {}
        with self.database.read() as connection:
            rows = connection.execute(
                "WITH requested AS (SELECT * FROM unnest(%s::text[],%s::text[]) AS p(resident_id,message_id)) "
                "SELECT input.resident_id,input.message_id,e.execution_id,e.status,greatest(e.finished_at,input.updated_at) AS finished_at,e.actor_ref "
                "FROM requested JOIN conversation_input_states input USING(resident_id,message_id) "
                f"JOIN LATERAL (SELECT e.* FROM {transaction_facts.input_facts()} i "
                f"JOIN {transaction_facts.execution_facts()} e USING(execution_id) "
                "WHERE i.message_id=input.message_id AND e.agent_id=input.resident_id "
                "ORDER BY e.created_at DESC,e.execution_id DESC LIMIT 1) e ON TRUE "
                f"WHERE input.state IN ('queued','running') AND e.status IN {TERMINAL_STATUS_SQL} "
                "AND input.group_id IS NULL AND (e.finished_at>=input.updated_at OR (e.status='failed' AND input.error_json->>'execution_id'=e.execution_id)) "
                "AND NOT EXISTS (SELECT 1 FROM resident_execution_work active WHERE active.resident_id=input.resident_id "
                "AND active.input_message_id=input.message_id) "
                "AND NOT EXISTS (SELECT 1 FROM resident_mailbox mailbox WHERE mailbox.resident_id=input.resident_id "
                "AND mailbox.message_id=input.message_id AND (mailbox.place<>'pending' OR "
                "e.status<>'failed' OR input.error_json->>'execution_id' IS DISTINCT FROM e.execution_id))",
                ([rid for rid,_ in pairs],[mid for _,mid in pairs]),
            ).fetchall()
        return {(row['resident_id'],row['message_id']): {
            'execution_id':row['execution_id'],'outcome':row['status'],
            'finished_at':iso_time(row['finished_at']),'actor':row['actor_ref'],
        } for row in rows}

    def acknowledge_resident_execution(self,resident_id,execution_id):
        def write(connection):
            connection.execute('SELECT resident_id FROM residents WHERE resident_id=%s FOR UPDATE', (resident_id,))
            revision,value = resident_execution_storage.read(connection,[resident_id],content=False).get(resident_id,(0,{}))
            if value.get('execution_id') != execution_id:
                return
            value['execution_acknowledged'] = True
            if resident_execution_storage.pending(value):
                revision = int(connection.execute("SELECT nextval('resident_execution_revision')").fetchone()[0])
                connection.execute("""UPDATE resident_execution_work SET revision=%s,
                    progress_json=progress_json || '{"execution_acknowledged":true}'::jsonb
                    WHERE resident_id=%s""", (revision, resident_id))
                from ..workflow.scheduled_changes import notify_resident
                notify_resident(connection, resident_id)
            else:
                self._release_execution(connection, resident_id,value)
                connection.execute('DELETE FROM resident_execution_work WHERE resident_id=%s',(resident_id,))
        self.database.write(write)

    def delete_resident_execution_record(self, resident_id):
        def write(connection):
            connection.execute('SELECT resident_id FROM residents WHERE resident_id=%s FOR UPDATE', (resident_id,))
            _revision,value = resident_execution_storage.read(connection,[resident_id],content=False).get(resident_id,(0,{}))
            if value.get('execution_id'):
                self._release_execution(connection, resident_id,value)
            connection.execute('DELETE FROM resident_execution_work WHERE resident_id=%s',(resident_id,))
            lineage_data_mailbox.sync_mailbox_queue(connection,resident_id,[])
        self.database.write(write)
