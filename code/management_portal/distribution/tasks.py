"""Recover the Web admission and observe stage reports from the release Family."""

from .run_storage import KIND, TERMINALS, runs as runs, write_stage as write_stage
from .service import dispatch_pending
from .store import ReleaseStore


def advance(identifier, payload):
    run = ReleaseStore().get_run(payload["run_id"])
    if run["task_id"] != identifier or run["state"] in TERMINALS:
        return None
    if run["state"] in {"awaiting_supervisor", "resolving"} and run["revision"] == 1:
        dispatch_pending(run)
    return 60


def expire(identifier, payload, reason):
    store = ReleaseStore()
    run = store.get_run(payload["run_id"])
    if run["task_id"] == identifier and run["state"] not in TERMINALS:
        store.report(
            run["run_id"],
            state="failed",
            stage="deadline",
            expected_revision=run["revision"],
            evidence={"reason": reason, "previous_stage": run["state"]},
        )


def register_handlers():
    from management_common.tasks.runtime import register

    register(KIND, advance, expire)
