"""Independent jobs can advance concurrently and rollback leaves no task history.

:module: workflow.paper
"""
from concurrent.futures import ThreadPoolExecutor

import pytest

from management_portal.features.paper import job_records, reading_jobs, state_store


def test_independent_jobs_can_be_claimed_while_one_is_locked(isolated_portal_case):
    def claim(identity):
        with state_store.database().transaction() as db:
            return job_records.claim_now(db, "paper-deep-read", identity, 30)

    with isolated_portal_case(), ThreadPoolExecutor(max_workers=1) as pool:
        for identity in ("first", "second"):
            state_store.append("deep_read_jobs", {"job_id": identity, "paper_id": "paper", "status": "queued"})
        with state_store.mutation_lock("deep_read_jobs", "first"):
            assert pool.submit(claim, "second").result(timeout=5)


def test_rolled_back_nested_update_leaves_no_result_or_task(isolated_portal_case):
    with isolated_portal_case():
        with pytest.raises(RuntimeError, match="rollback"):
            with state_store.database().transaction():
                reading_jobs._set_job("deep_read_jobs", "job", {"paper_id": "paper", "status": "queued"})
                raise RuntimeError("rollback")
        assert state_store.get("deep_read_jobs", "job") is None
        with state_store.database().read() as db:
            assert not db.execute(f"SELECT 1 FROM {job_records.tasks()} WHERE task_id='job'").fetchall()
