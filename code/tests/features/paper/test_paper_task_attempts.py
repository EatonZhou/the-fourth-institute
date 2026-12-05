"""Paper tasks retain their owner and reconcile collector deletion.

:module: workflow.paper
"""


import pytest

from management_portal.features.paper import job_records, state_store


def test_shared_attempt_owns_paper_progress_and_terminal_result():
    from management_common.tasks.attempts import attempt_scope
    from management_common.tasks.store import read_task
    from management_portal.features.paper.job_ownership import OwnershipLost

    job = {
        "job_id": "progress",
        "paper_id": "paper-demo",
        "created_by": "reader",
        "status": "queued",
    }
    state_store.append("deep_read_jobs", job)
    with state_store.database().transaction() as db:
        attempt = job_records.claim_now(db, "paper-deep-read", "progress", 30)
    with attempt_scope(attempt):
        seen = state_store.merge(
            "deep_read_jobs",
            "progress",
            {"status": "running", "step": "reading", "progress": 10},
        )
        assert (seen["status"], seen["step"], seen["progress"]) == (
            "running",
            "reading",
            10,
        )
        state_store.merge(
            "deep_read_jobs",
            "progress",
            {
                "status": "done",
                "step": "saved",
                "progress": 100,
                "analysis_path": "analysis.md",
            },
        )
        with pytest.raises(OwnershipLost):
            state_store.merge(
                "deep_read_jobs",
                "progress",
                {"status": "error", "error": "late attempt"},
            )
    state_store.delete_paper("deep_read_jobs", "paper-demo")
    with state_store.database().read() as db:
        row = read_task(db, "paper-deep-read", "progress")
        assert (row["actor"], row["subject"], row["state"]) == (
            "reader",
            "paper-demo",
            "succeeded",
        )
        assert row["progress"] == {"step": "saved", "percent": 100}
        assert row["result_ref"] == {"analysis_path": "analysis.md"}


def test_collector_deletion_waits_for_writer_then_finishes_retention(
    tmp_path, monkeypatch
):
    from management_common.database.time import instant
    from management_common.directory.retention import RetentionStore
    from management_common.tasks.attempts import attempt_scope
    from management_portal.features.paper import collection_jobs

    monkeypatch.setattr(
        collection_jobs, "_notify_paper_projection", lambda *a, **kw: None
    )
    state_store.append(
        "collector_jobs", {"job_id": "live", "status": "queued", "created_by": "alice"}
    )
    with state_store.database().transaction() as db:
        attempt = job_records.claim_now(db, "paper-collection", "live", 30)
    from management_common.tasks.store import read_task

    retention = RetentionStore()
    retention.declare(tmp_path, category="background", owner_id="live", created_at=instant(1))
    collection_jobs.delete_paper_collection_job({"job_id": "live"})
    assert state_store.collection_job("live") is None
    with state_store.database().read() as db:
        job = read_task(db, "paper-collection", "live")
        assert job["state"] == "running" and job["cancel_requested_at"] is not None
        assert db.execute(f"SELECT eligible_at FROM {retention.table} WHERE owner_id='live'").fetchone()[0] is None
    with attempt_scope(attempt):
        assert collection_jobs._set_paper_collection_job("live", {"status": "done"}) == {}
        collection_jobs.cancel_task("live", {})
    with state_store.database().read() as db:
        assert read_task(db, "paper-collection", "live")["state"] == "cancelled"
        assert db.execute(f"SELECT eligible_at FROM {retention.table} WHERE owner_id='live'").fetchone()[0] is not None
