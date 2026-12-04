"""Paper Collect jobs: starting, listing, recovering and deleting the paper:collector requests."""

from __future__ import annotations

from pathlib import Path
import secrets
import sys

from management_common.database.time import instant
from management_common.directory.retention import RetentionStore
from management_common.process.observation import process_is_alive
from management_common.tasks.store import read_task
from management_portal.features.paper import state_store as paper_state_store
from .state_store import collection_job as _paper_collection_job_by_id
from management_portal.features.paper.records import _now
from management_portal.features.paper.resident import _extract_json_object
from management_portal.features.paper.store import LOCK, PAPER_STORE_ROOT, _load_json, _notify_paper_projection

# paper_collector.run(job_id, backend=sys.modules[__name__]) also reads these names from this module.
from management_portal.features.paper.search import resource_index_papers
from management_portal.features.paper.store import WORKSPACE_ROOT


PAPER_COLLECTOR_WORK_ROOT = PAPER_STORE_ROOT / "_work" / "collector"


# Legacy or unconfirmed jobs cannot be resumed from a canonical input receipt.
_TERMINAL_STATUSES = {"done", "error", "cancelled", "deleted"}


def _all_paper_collection_jobs() -> list[dict]:
    return paper_state_store.records("collector_jobs")


def _set_paper_collection_job(job_id: str, patch: dict) -> dict:
    with LOCK, paper_state_store.locked("collector_jobs") as connection:
        current = _paper_collection_job_by_id(job_id)
        # Late progress/result callbacks cannot resurrect a deleted or ended job.
        # Only deletion and the writer's explicit release can change it further.
        if current and (current.get("deleted") or current.get("status") in _TERMINAL_STATUSES):
            if not patch.get("deleted"):
                return _reconcile_paper_collection_retention(current, connection=connection)
        if current and patch.get("status") in _TERMINAL_STATUSES and not patch.get("deleted"):
            from .job_records import tasks
            pending = connection.execute(f"SELECT cancel_requested_at FROM {tasks()} "
                                         "WHERE kind='paper-collection' AND task_id=%s FOR UPDATE", (job_id,)).fetchone()
            if pending and pending[0]:
                return current
        found = paper_state_store.merge("collector_jobs", job_id, {**patch, "updated_at": _now()})
        found = _reconcile_paper_collection_retention(found, connection=connection)
    _notify_paper_projection(job_id, fields=["collector"])
    return found


def _reconcile_paper_collection_retention(job: dict, *, connection) -> dict:
    """Finish only terminal work with no remaining writer, using its stored clock."""
    if job.get("status") not in _TERMINAL_STATUSES:
        return job
    task = read_task(connection, "paper-collection", job["job_id"])
    ended_at = task["ended_at"] if task else None
    if job.get("process_owner"):
        if process_is_alive(job["process_owner"]):
            return job
        ended_at = _confirm_collector_end(job["job_id"], connection=connection)
        job = _paper_collection_job_by_id(job["job_id"])
    if ended_at is None or ended_at <= instant(0):
        raise ValueError(f"Collector {job['job_id']} has no confirmed terminal time")
    RetentionStore().finish(job['job_id'], at=ended_at, connection=connection)
    return job


def _confirm_collector_end(job_id, *, connection):
    from .job_records import tasks

    ended_at = instant(_now())
    # A terminal transition clears the task lease. Confirm the final writer
    # clock under the same Paper transaction without reacquiring that lease.
    updated = connection.execute(
        f"""UPDATE {tasks()} SET ended_at=%s, updated_at=%s,
            result_ref=jsonb_set(result_ref, '{{collector_process_owner}}', '{{}}'::jsonb)
            WHERE kind='paper-collection' AND task_id=%s AND state IN ('succeeded','failed','cancelled')""",
        (ended_at, ended_at, job_id),
    )
    if not updated.rowcount:
        raise ValueError(f"Collector {job_id} has no terminal task")
    return ended_at


def _finish_paper_collection_job(job_id: str) -> None:
    """The writer acknowledges its last file access, including active deletion.

    The job clock and retention deadline commit together. A dead process that
    misses this acknowledgement is reconciled from its terminal job on listing.
    """
    with LOCK, paper_state_store.locked("collector_jobs") as connection:
        found = _paper_collection_job_by_id(job_id)
        if found is None:
            raise KeyError("paper collection job not found")
        if found.get('status') not in _TERMINAL_STATUSES:
            # A failed terminal-state commit is not an end receipt. The task
            # host must persist its outcome before retention can release files.
            return
        task = read_task(connection, "paper-collection", job_id)
        ended_at = task["ended_at"] if task else None
        if found.get("process_owner") or ended_at is None or ended_at <= instant(0):
            ended_at = _confirm_collector_end(job_id, connection=connection)
        RetentionStore().finish(job_id, at=ended_at, connection=connection)


def reconcile_collection_retention() -> dict:
    """Recover ended writers without waiting for a user to open the job list.

    This does not resume inputs or infer that an unfinished job has ended.
    Each terminal job owns its reconciliation; one invalid historical receipt
    must not prevent unrelated jobs from recording their release.
    """
    report = {'checked': 0, 'errors': []}
    for job in _all_paper_collection_jobs():
        if not job.get('deleted') and job.get('status') not in _TERMINAL_STATUSES:
            continue
        try:
            with LOCK, paper_state_store.locked('collector_jobs') as connection:
                current = _paper_collection_job_by_id(job['job_id'])
                if current is not None:
                    _reconcile_paper_collection_retention(current, connection=connection)
                    report['checked'] += 1
        except Exception as error:
            report['errors'].append(f"{job['job_id']}: {error}")
    return report


def _paper_collection_result_items(job: dict | None) -> list[dict]:
    if not job or job.get("deleted"):
        return []
    raw_results = job.get("results") if isinstance(job.get("results"), list) else []
    if not raw_results:
        result_path = str(job.get("result_path") or job.get("stdout_path") or "").strip()
        path = Path(result_path) if result_path else None
        parsed = {}
        if path and path.is_file():
            parsed = _load_json(path, {})
            if not isinstance(parsed, dict):
                try:
                    parsed = _extract_json_object(path.read_text(encoding="utf-8", errors="replace"))
                except (OSError, ValueError):  # unreadable, or no JSON object in the output
                    parsed = {}
        raw_results = parsed.get("registered") if isinstance(parsed.get("registered"), list) else []
    results = []
    seen = set()
    for idx, item in enumerate(raw_results):
        if not isinstance(item, dict):
            continue
        paper_id = str(item.get("paper_id") or "").strip()
        if not paper_id or paper_id in seen:
            continue
        seen.add(paper_id)
        results.append({
            "paper_id": paper_id,
            "rank": idx + 1,
            "title": str(item.get("title") or "").strip(),
        })
    return results


def _paper_collection_result_map(job_id: str) -> dict[str, dict]:
    job = _paper_collection_job_by_id(job_id)
    result_map = {}
    for item in _paper_collection_result_items(job):
        paper_id = str(item.get("paper_id") or "").strip()
        if paper_id and paper_id not in result_map:
            result_map[paper_id] = item
    return result_map


def _paper_collection_filter_summary(job_id: str) -> dict | None:
    job = _paper_collection_job_by_id(job_id)
    if not job or job.get("deleted"):
        return None
    results = _paper_collection_result_items(job)
    return {
        "job_id": str(job.get("job_id") or ""),
        "direction": str(job.get("direction") or ""),
        "status": str(job.get("status") or ""),
        "result_count": len(results),
        "registered_count": int(job["registered_count"] if job.get("registered_count") is not None else len(results)),
        "summary": str(job.get("summary") or ""),
        "error": str(job.get("error") or ""),
        "updated_at": int(job.get("updated_at") or 0),
    }


def list_paper_collection_jobs(actor: str = "") -> dict:
    jobs = [job for job in _all_paper_collection_jobs() if not job.get("deleted")]
    jobs.sort(key=lambda item: int(item.get("updated_at") or item.get("created_at") or 0), reverse=True)
    return {"jobs": [_public_paper_collection_job(job) for job in jobs[:30]]}


def start_paper_collection(payload: dict, actor: str = "") -> dict:
    from management_portal.features.paper.collector import CONTRACT, MAX_DIRECTION_CHARS, require_actor

    actor = require_actor(actor)
    direction = str(payload.get("direction") or payload.get("query") or "").strip()
    if not direction:
        raise ValueError("collection direction required")
    if len(direction) > MAX_DIRECTION_CHARS:
        raise ValueError(f"collection direction exceeds {MAX_DIRECTION_CHARS} characters; no input was truncated")
    try:
        max_papers = int(payload.get("max_papers") or 50)
    except (TypeError, ValueError, OverflowError):
        max_papers = 50
    max_papers = max(1, min(50, max_papers))
    job_id = f"collector-{secrets.token_hex(6)}"
    job = {
        "job_id": job_id,
        "direction": direction,
        "collector_contract": CONTRACT,
        "requested_message_id": f"msg_{secrets.token_hex(16)}",
        "max_papers": max_papers,
        "status": "queued",
        "step": "queued",
        "progress": 0,
        "created_by": str(actor or "").strip(),
        "created_at": _now(),
        "updated_at": _now(),
        "registered_count": 0,
        "error": "",
        "summary": "",
    }
    with LOCK, paper_state_store.locked("collector_jobs") as connection:
        paper_state_store.append("collector_jobs", job)
    return _public_paper_collection_job(job)


def delete_paper_collection_job(payload: dict, actor: str = "") -> dict:
    job_id = str(payload.get("job_id") or "").strip()
    if not job_id:
        raise ValueError("paper collection job id required")
    with LOCK, paper_state_store.locked("collector_jobs") as connection:
        job = _paper_collection_job_by_id(job_id)
        if not job or job.get("deleted"):
            raise KeyError("paper collection job not found")
        from .job_records import tasks
        row = connection.execute(f"""SELECT state FROM {tasks()} WHERE kind='paper-collection'
            AND task_id=%s FOR UPDATE""", (job_id,)).fetchone()
        if row["state"] in {"running", "expiring"}:
            from management_common.tasks.store import request_cancel
            request_cancel(connection, "paper-collection", job_id)
            _set_paper_collection_job(job_id, {"deleted": True})
        else:
            _set_paper_collection_job(job_id, {"deleted": True, "status": "deleted", "step": "deleted", "progress": 100})
    return {"ok": True, "job_id": job_id}


def run_task(job_id, payload):
    from management_common.operation.identity import operation_identity_scope
    from management_common.principal.principal_core import OperationIdentity
    from .collector import require_job_input
    job = _paper_collection_job_by_id(job_id)
    if not job or job.get("deleted") or job.get("status") in _TERMINAL_STATUSES:
        return
    # Only admission under require_actor can create a task carrying this principal.
    # Never recover authority from a legacy collector row.
    actor = payload.get("actor")
    if not actor or actor != job.get("created_by"):
        expire_task(job_id, payload, "Missing verified Collector admission")
        return
    try:
        require_job_input(job)
    except RuntimeError as exc:
        expire_task(job_id, payload, str(exc))
        return
    with operation_identity_scope(OperationIdentity.for_actor(actor)):
        _run_paper_collection_job(job_id)


def cancel_task(job_id, payload):
    """The scanner serializes cancellation with the writer's last file access."""
    with LOCK, paper_state_store.locked("collector_jobs") as connection:
        job = _paper_collection_job_by_id(job_id)
        if not job or job["status"] in _TERMINAL_STATUSES:
            return
        stopped = paper_state_store.merge("collector_jobs", job_id, {
            "status": "cancelled", "step": "cancelled", "updated_at": _now()})
        _reconcile_paper_collection_retention(stopped, connection=connection)


def expire_task(job_id, payload, reason):
    with LOCK, paper_state_store.locked("collector_jobs"):
        job = _paper_collection_job_by_id(job_id)
        if job and not job.get("deleted") and job.get("status") not in _TERMINAL_STATUSES:
            _set_paper_collection_job(job_id, {"status": "error", "step": "error", "error": str(reason)})


def _public_paper_collection_job(job: dict) -> dict:
    from management_portal.features.paper.projection import input_receipt

    result_count = len(_paper_collection_result_items(job))
    registered_count = int(job["registered_count"] if job.get("registered_count") is not None else result_count)
    invocation = job.get("invocation")
    return {
        "job_id": str(job.get("job_id") or ""),
        "direction": str(job.get("direction") or ""),
        "max_papers": int(job.get("max_papers") or 0),
        "status": str(job.get("status") or "queued"),
        "step": str(job.get("step") or ""),
        "progress": int(job.get("progress") or 0),
        "created_by": str(job.get("created_by") or ""),
        "created_at": int(job.get("created_at") or 0),
        "updated_at": int(job.get("updated_at") or 0),
        "registered_count": registered_count,
        "result_count": result_count,
        "invocation": input_receipt(invocation) if isinstance(invocation, dict) and invocation else None,
        "summary": str(job.get("summary") or ""),
        "error": str(job.get("error") or ""),
        "stdout_path": str(job.get("stdout_path") or ""),
        "stderr_path": str(job.get("stderr_path") or ""),
        "result_path": str(job.get("result_path") or ""),
    }


def _run_paper_collection_job(job_id: str) -> None:
    from management_portal.features.paper.collector import run

    from .job_records import claimed
    with claimed("paper-collection", job_id) as attempt:
        if attempt:
            run(job_id, backend=sys.modules[__name__])
