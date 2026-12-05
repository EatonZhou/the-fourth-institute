"""Publish one accepted input or control revision using its fenced task attempt."""
import logging

from management_common.tasks.attempts import TaskFailure, observation_delay

from .. import publication_tasks as tasks
from ..lineage import message_events as lineage_message_events
from . import catalog as resident_catalog, execution_work as resident_execution_work
from . import input_queue_domain as resident_input_queue_domain

LOGGER = logging.getLogger(__name__)


def run(task_id, payload):
    from ..state_store import get_lineage_data_store
    from .conversation_stream import get_repository
    resident_id, message_id = payload["resident_id"], payload["message_id"]
    failure = None
    outstanding = False
    if payload["terminal_pending"]:
        repo = get_repository()
        key = (resident_id, message_id)
        repo.publish_archived_input_state(*key)
        state = repo.input_statuses_by_id([key]).get(key, {})
        error = state.get("error") or {}
        if state.get("state") == "failed" and error.get("retryable", (error.get("details") or {}).get("retryable")) is False:
            failure = TaskFailure(f"{error.get('code') or 'input.failed'}: {error.get('message') or message_id}")
        if state.get("state") in {"running", "queued"}:
            with get_lineage_data_store().database.read() as c:
                # A reopened input supersedes the previous archive observation.
                newer = c.execute(f"SELECT 1 FROM {tasks.table()} WHERE kind=%s AND subject=%s "
                                  "AND payload->>'message_id'=%s AND (payload->>'revision')::bigint>%s",
                                  (tasks.DELIVERY, resident_id, message_id, payload["revision"])).fetchone()
            outstanding = not newer
    try:
        record = resident_catalog.get_catalog().get(resident_id)
    except KeyError:
        record = None
    if record is not None:
        job = resident_execution_work.read(record)
        if job.get("stop_requested_at") and resident_execution_work.is_active(job):
            from ..lifecycle import notify_execution_cancellation
            notify_execution_cancellation(resident_execution_work.submitted_execution_id(job), str(job.get("actor") or ""))
        settled = True
        if resident_execution_work.send_now_inputs(job):
            settled = resident_input_queue_domain.reconcile_queued_turn_inputs(resident_id, str(job.get("execution_id") or ""))
        resident_execution_work.project_latest_conversation_state(record, job)
        resident_execution_work.notify_changed(record)
        if message_id:
            lineage_message_events.wake_watchers(record, message_id)
        # Checkpoint retention runs during admission with identity-only records.
        # Filesystem cleanup belongs to this durable, hydrated publication step;
        # a cleanup failure retains the work without rejecting an accepted input.
        from . import media_domain as resident_media_domain
        resident_media_domain.cleanup_expired_input_images(record)
        if not settled:
            return observation_delay()
    return observation_delay() if outstanding else failure


def recover():
    from ..state_store import get_lineage_data_store
    from .conversation_stream import get_repository
    store = get_lineage_data_store()
    with store.database.read() as connection:
        active = connection.execute(
            "SELECT i.resident_id,i.message_id FROM conversation_input_states i "
            "WHERE i.state IN ('running','queued') AND i.group_id IS NULL "
            "AND NOT EXISTS (SELECT FROM resident_mailbox m WHERE (m.resident_id,m.message_id)="
            "(i.resident_id,i.message_id) AND (m.place<>'pending' OR NOT i.error_json ? 'execution_id')) "
            "AND NOT EXISTS (SELECT FROM resident_execution_work w "
            "WHERE w.resident_id=i.resident_id AND w.input_message_id=i.message_id)"
        ).fetchall()
    for resident_id, message_id in store.terminal_input_receipts([(r["resident_id"], r["message_id"]) for r in active]):
        try:
            get_repository().publish_archived_input_state(resident_id, message_id)
        except Exception:
            LOGGER.exception("Could not reconcile archived input %s of %s", message_id, resident_id)
