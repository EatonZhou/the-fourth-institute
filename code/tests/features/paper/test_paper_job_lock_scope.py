"""Independent jobs can advance concurrently and rollback leaves no task history.

:module: workflow.paper
"""
from management_portal.features.paper import metadata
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


def test_scanner_reclaim_fences_paper_file_and_inline_execution(isolated_portal_case, tmp_path, monkeypatch):
    from management_common.tasks import store as tasks
    from management_common.tasks.attempts import attempt_scope
    from management_portal.features.paper import job_ownership, registration_drafts, task_queue

    path = tmp_path
    initial = {"status":"queued"}
    monkeypatch.setattr(registration_drafts, "_paper_registration_draft_dir", lambda _: path)
    kind, key = "paper-registration-draft", "original"
    with isolated_portal_case():
        metadata.write("draft", path, initial)
        task_queue.enqueue("registration-draft", key, {})
        db = state_store.database()
        def claim(owner):
            with db.transaction() as connection:
                return tasks.claim_one(connection, owner, kind, key, owner_service="Web", lease_seconds=60)
        first = claim("scanner")
        with job_records.claimed(kind, key) as inline:
            assert inline is None
        with db.transaction() as connection:
            connection.execute(f"UPDATE {job_records.tasks()} SET lease_until=now() WHERE kind=%s AND task_id=%s", (kind, key))
        second = claim("scanner")
        assert second["attempts"] == first["attempts"] + 1
        with attempt_scope(first):
            tasks.current_attempt()["attempts"] = second["attempts"]
            with pytest.raises(job_ownership.OwnershipLost):
                registration_drafts._set_paper_registration_draft(key, {"step": "stale"})
            assert metadata.read("draft", path) == initial
        with attempt_scope(second):
            registration_drafts._set_paper_registration_draft(key, {"step": "current"})
        assert metadata.read("draft", path)["step"] == "current"
        assert tasks.current_attempt() is None
