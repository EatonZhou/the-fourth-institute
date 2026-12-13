"""Submit Paper tasks, sharing the caller's transaction when supplied."""
from datetime import datetime, timezone

from management_common.resource.lifecycle import current_lifecycle
from management_common.tasks import store
from management_common.tasks.kinds import declaration

from .state_schema import database

SUMMARY_INPUT_SCHEMA = "tfi.paper-summary-input"


def new_summary_input() -> dict:
    return {"schema": SUMMARY_INPUT_SCHEMA, "phase": "new"}


def enqueue(kind, task_id, payload, *, connection=None, created_at=None, subject="", actor=""):
    deadline = (datetime.fromtimestamp(created_at, timezone.utc) + declaration("paper-" + kind).lifetime
                if created_at is not None else None)
    scope_id = current_lifecycle()
    if scope_id:
        payload = {**payload, "lifecycle_id": scope_id}
    options = dict(kind="paper-" + kind, task_id=task_id, payload=payload,
                   deadline_at=deadline, subject=subject or payload.get("paper_id", ""),
                   actor=actor or payload.get("actor", ""))

    def accept(conn):
        if kind == "summary":
            # A retried registration can arrive after the worker checkpointed its
            # original input. Compare admission facts independently of that checkpoint.
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                         ("paper-summary-admission:" + task_id,))
            old = store.read_task(conn, options["kind"], task_id)
            if old is not None:
                original = {k: v for k, v in old["payload"].items()
                            if k != "run_data" and (k != "job_id" or k in payload)}
                if original != payload or old["subject"] != options["subject"] or old["actor"] != options["actor"]:
                    raise ValueError("Paper summary ID reused with different input")
                return False
            options["payload"] = {**payload, "run_data": {"summary_input": new_summary_input()}}
        return store.enqueue(conn, **options)

    if connection is not None:
        return accept(connection)
    with database().transaction() as conn:
        return accept(conn)
