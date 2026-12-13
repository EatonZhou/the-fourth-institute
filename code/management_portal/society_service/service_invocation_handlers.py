"""Scanner recovery of frozen plans and cancellation acknowledgements."""
from .service_invocation_tasks import KIND, CANCEL, OUTCOME


def advance(task_id, facts):
    from .service_invocation_domain import get_invocation

    receipt = get_invocation(job=facts, surface=facts["surface"])["receipt"]
    return None if receipt["status"] in OUTCOME else 30


def expire(task_id, facts, reason):
    from .service_invocation_store import get_store

    store = get_store()
    store.fail(facts, facts["surface"], reason=reason)
    # The same transaction admitted a fenced cancellation task for any active
    # inputs. The caller may die after the fence and before contacting a Resident.


def cancel_invocation(task_id, facts):
    from .service_invocation_domain import cancel_invocation as cancel

    cancel(job=facts, surface=facts["surface"])


def cancel_inputs(task_id, facts):
    from .service_invocation_store import _cancel_pending, get_store

    _cancel_pending(facts, facts["surface"])
    pending = get_store().cancellation_targets(facts, facts["surface"])
    return 30 if any(batch["run_generation"] == facts["run_generation"] for batch in pending) else None


def expire_cancellation(task_id, facts, reason):
    if cancel_inputs(task_id, facts):
        raise RuntimeError("Resident input cancellation still unacknowledged")


def register_handlers():
    from management_common.tasks.runtime import register

    register(KIND, advance, expire, on_cancel=cancel_invocation)
    register(CANCEL, cancel_inputs, expire_cancellation)
