"""Persist one summary input at admission and resume its original receipt."""
import re

from ...society_service.workflow.paper_summary import SummarySubmissionDenied, summary_scope
from ... import permission_system
from ...resources import get_resource_service
from . import projection as projection
from . import store as store
from .resident import normalize_task_result
from .records import _now
from . import task_admission
from ...society_service.workflow.lineage_workflows import WorkflowFailed, WorkflowPending

SCHEMA = task_admission.SUMMARY_INPUT_SCHEMA
new_input = task_admission.new_summary_input
CONFIRMATION_SECONDS = 900
FIRST_RECHECK_SECONDS = 5
MAX_RECHECK_SECONDS = 60


def confirmation_failure(state, exc, now):
    receipt = state.get("receipt") or {}
    rejected = isinstance(exc, (WorkflowFailed, SummarySubmissionDenied))
    if rejected or (
            isinstance(exc, projection.PaperInputIdentityError) and not receipt.get("input_message_id")):
        reason = str(getattr(exc, "handle", {}).get("submission_reason") or exc)
        receipt = {**receipt, "submission_reason": reason}
        if rejected:
            receipt["submission_state"] = "not_submitted"
        return {"status": "error", "step": "error", "finished_at": now, "error": reason,
                "summary_input": {**state, "receipt": receipt}}
    if receipt.get("input_message_id"):
        return {"status": "running", "step": "waiting for Resident", "error": str(exc)}
    deadline = state.get("confirmation_deadline") or now + CONFIRMATION_SECONDS
    if now >= deadline:
        return {"status": "error", "step": "error", "finished_at": now,
                "error": f"Summary submission confirmation timed out: {exc}"}
    delay = min(MAX_RECHECK_SECONDS, max(FIRST_RECHECK_SECONDS, 2 * state.get("recheck_delay", 0)))
    return {"status": "running", "step": "confirming submission", "error": str(exc),
            "summary_input": {**state, "confirmation_deadline": deadline,
                              "recheck_delay": delay, "recheck_at": min(deadline, now + delay)}}


def require_paper_read(paper_id, actor):
    if not actor or not isinstance(paper_id, str) or not re.fullmatch(r"paper_[0-9a-f]{12}", paper_id):
        raise ValueError("Summary requires a registered Paper and its caller")
    if paper_id not in permission_system.permitted_ids(actor, "ReadResource", "address", [paper_id]):
        raise PermissionError("Paper summary requires current Paper read permission")
    get_resource_service().get(paper_id, actor=actor)


def summary_state(paper_id, job_id, actor):
    from management_common.principal.principal_core import is_user_or_resident

    job = store._paper_run_record_by_job_id(paper_id, job_id)
    if (not is_user_or_resident(actor) or job.get("job_id") != job_id
            or job.get("paper_id") != paper_id):
        raise PermissionError("Paper summary task does not match the request")
    return validate_job(job, actor)


def validate_job(job: dict, actor: str) -> dict:
    if not actor or job.get("actor") != actor:
        raise PermissionError("Summary recovery requires the original current caller")
    if job.get("kind") != "summary":
        raise ValueError("Summary job required")
    state = job.get("summary_input")
    if not isinstance(state, dict) or state.get("phase") not in ("new", "dispatching", "generated"):
        raise projection.InputConfirmationPending("Summary has no verified input locator; no input resubmitted")
    require_paper_read(job.get("paper_id"), actor)
    return dict(state)


def reply(*, paper_id: str, job_id: str, actor: str, prompt: str, metadata: dict) -> tuple[str, dict]:
    job = store._paper_run_record_by_job_id(paper_id, job_id)
    state = validate_job(job, actor)

    def save(**patch):
        nonlocal state
        updated = {**state, **patch}
        store._update_paper_run_record(paper_id, {"job_id": job_id, "summary_input": updated})
        state = updated  # A failed write must not advance the in-memory intent.

    def remember(receipt):
        current = projection.input_receipt(receipt)
        previous = state.get("receipt") or {}
        # Use the same identity merge as the shared Paper projection. In
        # particular an assignment cannot erase an accepted input identity.
        save(receipt=projection._merge_receipt(previous, current))

    if state.get("result"):
        result = state["result"]
    elif state["phase"] != "new":
        receipt = state.get("receipt") or {}
        if not receipt:
            raise projection.InputConfirmationPending("Summary submission locator unavailable; no input resubmitted")
        with summary_scope(paper_id=paper_id, job_id=job_id, actor=actor):
            confirmed = projection.confirm_input(actor=actor, receipt=receipt)
            remember(confirmed)
            result = projection.resume(actor=actor, resident_id=confirmed["resident_id"],
                lineage_id=confirmed["lineage_id"], message_id=confirmed["input_message_id"],
                receipt=confirmed, on_submitted=remember)
    else:
        save(phase="dispatching", business_ref=job_id, confirmation_deadline=_now() + CONFIRMATION_SECONDS,
             material_version=str(metadata.get("material_version") or ""))
        try:
            with summary_scope(paper_id=paper_id, job_id=job_id, actor=actor):
                result = projection.turn(actor=actor, prompt=prompt, resident_scope="paper:summary", cwd="",
                    business_ref=job_id, metadata={**metadata, "material_attempt": job_id},
                    on_assigned=remember, on_submitted=remember)
        except (WorkflowPending, WorkflowFailed) as exc:
            remember(projection.receipt_from_resident_handle(exc.handle))
            raise
    # Cache output before artifact writes: a filesystem failure must not cause
    # another model call. Persist only this summary's content/usage/identity.
    remember(result["invocation"])
    result = {key: result.get(key) for key in ("message", "usage", "invocation")}
    save(phase="generated", result=result)
    content = str(result.get("message") or "").strip()
    if not content:
        raise ValueError("paper:summary returned an empty reply")
    usage = dict(result.get("usage") or {})
    usage["invocation"] = state["receipt"]
    usage["summary_source_version"] = state.get("material_version", "")
    return normalize_task_result(content, usage, markdown=False)
