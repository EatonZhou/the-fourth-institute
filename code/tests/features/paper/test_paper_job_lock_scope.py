"""Paper state transactions and their run-file projections.

:module: workflow.paper
"""
from concurrent.futures import ThreadPoolExecutor
import multiprocessing
from pathlib import Path

import pytest

from management_portal.features.paper import reading_jobs, state_store
from tests.support.runtime_configuration_support import bind_child_database, child_database_environment

KIND = "deep_read_jobs"


def test_independent_jobs_can_be_claimed_while_one_is_locked(isolated_portal_case):
    from management_portal.features.paper import job_ownership

    with isolated_portal_case(), ThreadPoolExecutor(max_workers=1) as pool:
        for identity in ("first", "second"):
            state_store.append(KIND, {"job_id": identity, "paper_id": "paper", "status": "queued"})
        with state_store.mutation_lock(KIND, "first"):
            assert pool.submit(job_ownership.claim, "second").result(timeout=5)


def test_rolled_back_nested_update_leaves_no_run_file(isolated_portal_case, monkeypatch):
    with isolated_portal_case():
        published = []
        monkeypatch.setattr(reading_jobs, "_publish_run_record", lambda *args: published.append(args))
        with pytest.raises(RuntimeError, match="rollback"):
            with state_store.database().transaction():
                reading_jobs._set_job_with_run_record(KIND, "job", {"paper_id": "paper", "status": "running"})
                assert not published
                raise RuntimeError("rollback")
        assert not published
        assert state_store.get(KIND, "job") is None


def _commit_then_delay_file(root, committed, proceed):
    bind_child_database()
    reading_jobs.PAPER_STORE.root = Path(root)
    def write(job):
        (Path(root) / "published").write_text(job["status"])
    reading_jobs.PAPER_STORE.write_run_record = write
    with state_store.database().transaction():
        def delay():
            committed.set()
            assert proceed.wait(15)
        state_store.database().database.after_commit(delay)
        reading_jobs._set_job_with_run_record(KIND, "job", {"paper_id": "paper", "status": "running"})


def test_delayed_process_publishes_latest_commit(isolated_portal_case, monkeypatch):
    with isolated_portal_case() as root:
        environment = child_database_environment()
        for name in ("TFI_PYTEST_CHILD_DATABASE_URL", "TFI_PYTEST_CHILD_DATABASE_NAMESPACE",
                     "TFI_PYTEST_CHILD_RESOURCE_SCHEMA"):
            monkeypatch.setenv(name, environment[name])
        monkeypatch.setattr(reading_jobs.PAPER_STORE, "root", root)
        sink = root / "published"
        monkeypatch.setattr(reading_jobs.PAPER_STORE, "write_run_record", lambda job: sink.write_text(job["status"]))
        ctx = multiprocessing.get_context("spawn")
        committed, proceed = ctx.Event(), ctx.Event()
        process = ctx.Process(target=_commit_then_delay_file, args=(str(root), committed, proceed))
        process.start()
        try:
            assert committed.wait(15)
            reading_jobs._set_job_with_run_record(KIND, "job", {"status": "done"})
            assert sink.read_text() == "done"
        finally:
            proceed.set()
            process.join(15)
            if process.is_alive():
                process.terminate()
                process.join(5)
        assert process.exitcode == 0
        assert sink.read_text() == "done"
