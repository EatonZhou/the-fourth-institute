"""Read the latest durable extraction attempt and its current worker status."""
from .store import _iter_paper_run_records


def _latest_assets_job(paper_id: str) -> dict:
    # Finishing an older PDF's job must not make it the current PDF's job.
    return max(_iter_paper_run_records(paper_id, kind="assets"), default={},
               key=lambda job: (int(job.get("created_at_ns") or int(job.get("queued_at") or 0) * 10**9),
                                str(job.get("job_id") or "")))


def assets_job_status(paper_id: str) -> dict:
    """Observe durable state without replaying work or using its stored author."""
    job = dict(_latest_assets_job(paper_id))
    if job:
        job["retryable"] = job.get("status") in {"interrupted", "failed", "error", "skipped"}
    return job
