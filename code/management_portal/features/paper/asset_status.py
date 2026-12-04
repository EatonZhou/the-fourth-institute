"""Read the latest durable extraction attempt and its current worker status."""
from .run_records import records


def _latest_assets_job(paper_id: str) -> dict:
    return next(records(paper_id, "assets", latest_assets=True), {})


def assets_job_status(paper_id: str) -> dict:
    """Observe durable state without replaying work or using its stored author."""
    job = dict(_latest_assets_job(paper_id))
    if job:
        job["retryable"] = job.get("status") in {"interrupted", "failed", "error", "skipped"}
    return job
