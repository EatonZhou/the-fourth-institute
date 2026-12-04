"""Durable, coalesced publication of accepted inputs and Resident control state.

Admission commits this work with the Job. The coordinator (including its
restart scan) owns projection, watcher wakeups and exact-turn dispatch.
"""
from __future__ import annotations

import logging

from .delivery_storage import TABLE

LOGGER = logging.getLogger(__name__)


def pending_ids():
    from ..state_store import get_lineage_data_store
    with get_lineage_data_store().database.read() as connection:
        return [row["resident_id"] for row in connection.execute(
            f"SELECT DISTINCT resident_id FROM {TABLE} ORDER BY resident_id"
        ).fetchall()]


def drain(resident_id):
    """Retry idempotent effects outside state locks; acknowledge only this revision."""
    from . import catalog as resident_catalog, execution_work as resident_execution_work; from ..lineage import message_events as lineage_message_events
    from . import input_queue_domain as resident_input_queue_domain
    from ..state_store import get_lineage_data_store
    store = get_lineage_data_store()
    with store.database.read() as connection:
        rows = connection.execute(
            f"SELECT message_id,revision,terminal_pending FROM {TABLE} WHERE resident_id=%s ORDER BY revision,message_id",
            (resident_id,),
        ).fetchall()
    if not rows:
        return True
    from .conversation_stream import get_repository
    outstanding = set()
    for row in rows:
        if row["terminal_pending"]:
            repository = get_repository()
            key = (resident_id, row["message_id"])
            repository.publish_archived_input_state(*key)
            state = repository.input_statuses_by_id([key]).get(key, {})
            if state.get("state") in {"running", "queued"}:
                # A later pass can see the archived execution. A deliberate
                # requeue clears the old terminal request in its own transaction.
                outstanding.add(row["message_id"])
    try:
        record = resident_catalog.get_catalog().get(resident_id)
    except KeyError:
        record = None
    if record is not None and not record.get("deleted_at"):
        job = resident_execution_work.read(record)
        if job.get("stop_requested_at") and resident_execution_work.is_active(job):
            from ..lifecycle import notify_execution_cancellation
            notify_execution_cancellation(resident_execution_work.submitted_execution_id(job), str(job.get("actor") or ""))
        settled = True
        if resident_execution_work.send_now_inputs(job):
            settled = resident_input_queue_domain.reconcile_queued_turn_inputs(resident_id, str(job.get("execution_id") or ""))
        resident_execution_work.project_latest_conversation_state(record, job)
        resident_execution_work.notify_changed(record)
        for row in rows:
            if row["message_id"]:
                lineage_message_events.wake_watchers(record, row["message_id"])
        # Checkpoint retention runs during admission with identity-only records.
        # Filesystem cleanup belongs to this durable, hydrated publication step;
        # a cleanup failure retains the work without rejecting an accepted input.
        from . import media_domain as resident_media_domain
        resident_media_domain.cleanup_expired_input_images(record)
        if not settled:
            return False
    store.database.write(lambda connection: connection.executemany(
        f"DELETE FROM {TABLE} WHERE resident_id=%s AND message_id=%s AND revision=%s",
        [(resident_id, row["message_id"], row["revision"]) for row in rows if row["message_id"] not in outstanding],
    ))
    return not outstanding


def recover():
    from ..state_store import get_lineage_data_store
    from .conversation_stream import get_repository
    store = get_lineage_data_store()
    with store.database.read() as connection:
        active = connection.execute(
            "SELECT i.resident_id,i.message_id FROM conversation_input_states i "
            "WHERE i.state IN ('running','queued') AND i.group_id IS NULL "
            "AND NOT EXISTS (SELECT FROM resident_mailbox m WHERE (m.resident_id,m.message_id)="
            "(i.resident_id,i.message_id)) AND NOT EXISTS (SELECT FROM resident_execution_work w "
            "WHERE w.resident_id=i.resident_id AND w.input_message_id=i.message_id)"
        ).fetchall()
    for resident_id, message_id in store.terminal_input_receipts([(r["resident_id"], r["message_id"]) for r in active]):
        try:
            get_repository().publish_archived_input_state(resident_id, message_id)
        except Exception:
            LOGGER.exception("Could not reconcile archived input %s of %s", message_id, resident_id)
    for resident_id in pending_ids():
        try:
            drain(resident_id)
        except Exception:
            LOGGER.exception("Resident delivery publication remains pending for %s", resident_id)
