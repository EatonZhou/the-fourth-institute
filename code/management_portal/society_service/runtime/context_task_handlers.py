"""SocietyService execution and expiry for discovery and saved search tasks."""

from management_common.tasks.attempts import current_attempt
from management_portal.society_service.resident_context import tasks as work
from management_portal.society_service.resident_context.service import resident_context
from management_portal.resources import semantic_search_storage as search
from management_portal.resources.semantic_search_runs import (
    require_current_run,
    SearchRunSuperseded,
)

from . import shared_search_adapter


def run_summary(task_id, payload):
    context = resident_context()
    row = current_attempt()
    if row and row["state"] == "running":
        job = work.project(row)
        if payload.get("evidence"):
            # A Resident's lease expired. The same evidence can be claimed again.
            context.store.mark_ready(job, payload["evidence"])
        else:
            context.prepare(job)


def expire_summary(task_id, payload, reason):
    # The scanner records the deadline failure on the task; the parked-input
    # fingerprint is captured on the next catalog reconciliation.
    return None


def run_embedding(task_id, payload):
    resident_context().embed(payload)


def expire_embedding(task_id, payload, reason):
    return None


def run_search(task_id, payload):
    try:
        job = shared_search_adapter.authoritative_job(
            payload["search_id"], payload["surface"], payload["run_generation"]
        )
        return shared_search_adapter.run_search_job(
            job["search_id"], job["surface"], job["run_generation"]
        )
    except SearchRunSuperseded:
        return None


def expire_search(task_id, payload, reason):
    from management_portal.resources.semantic_search_jobs import search_by_id

    job = search_by_id(payload["surface"], payload["search_id"])
    try:
        require_current_run(job, payload["run_generation"])
    except SearchRunSuperseded:
        return
    shared_search_adapter.cancel_run(job)


def cancel_search(task_id, payload):
    from management_portal.resources.semantic_search_jobs import search_by_id
    from management_portal.resources.semantic_search_runtime import CONTRACT
    from .shared_search_invocation import cancel_shared_search_invocation

    current = search_by_id(payload["surface"], payload["search_id"])
    job = {
        **payload,
        "created_by": payload.get("creator") or current_attempt()["actor"],
        "execution_contract": CONTRACT,
    }
    cancel_shared_search_invocation(
        job=job,
        surface=payload["surface"],
        deleted=not current or bool(current.get("deleted")),
    )


def register():
    from management_portal.resources import business_tasks

    business_tasks.register(work.SUMMARY, run_summary, expire_summary)
    business_tasks.register(work.EMBEDDING, run_embedding, expire_embedding)
    business_tasks.register(
        search.KIND, run_search, expire_search, on_cancel=cancel_search
    )
