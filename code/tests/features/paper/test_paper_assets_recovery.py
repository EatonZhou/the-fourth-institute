"""Persisted PDF asset tasks are observable and explicitly retryable after restart.

:design: decision_528bf9985705


:module: workflow.paper
"""
import json
import os
from pathlib import Path
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from management_portal.resources import business_tasks; from management_portal.features.paper import assets as assets, store as paper_store; from management_portal import permission_system

PAPER = "paper_0123456789ab"


@pytest.fixture
def jobs(tmp_path, monkeypatch):
    """Real run-record JSON and locks, synthetic paper/PDF and extraction adapters."""
    bundle = tmp_path / "paper"
    bundle.mkdir()
    manifest = {"paper_id": PAPER}
    monkeypatch.setattr(paper_store.PAPER_STORE, "manifest_for_paper_id", lambda _: (bundle / "manifest.json", manifest))
    monkeypatch.setattr(paper_store.PAPER_STORE, "paper_dir_from_manifest", lambda *_: bundle)
    monkeypatch.setattr(paper_store, "_notify_paper_projection", lambda *_a, **_kw: None)
    monkeypatch.setattr(assets, "PAPER_ASSETS_WORK_ROOT", tmp_path / "locks")
    paper = {"id": PAPER}
    monkeypatch.setattr(assets, "_paper_by_id", lambda _: paper)
    pdf = bundle / "paper.pdf"
    pdf.write_bytes(b"synthetic PDF; never parsed")
    monkeypatch.setattr(assets, "_local_pdf_for_paper", lambda _: pdf)
    allowed = Mock(side_effect=lambda actor, *_: {PAPER} if actor == "current-caller" else set())
    monkeypatch.setattr(permission_system, "permitted_ids", allowed)
    refs = Mock(return_value={"count": 3})
    figures = Mock(return_value={"count": 2})
    monkeypatch.setattr(assets, "extract_refs", refs)
    monkeypatch.setattr(assets, "extract_figures", figures)
    launch = Mock(wraps=assets.enqueue)
    monkeypatch.setattr(assets, "enqueue", launch)
    return SimpleNamespace(bundle=bundle, paper=paper, launch=launch, allowed=allowed, refs=refs, figures=figures)


def save(**changes):
    job = dict(job_id="assets-fixture", kind="assets", status="queued", queued_at=1, actor="old-author")
    job.update(changes)
    assets._write_paper_run_record(PAPER, job)
    return job


def retry():
    return assets.retry_assets({"paper_id": PAPER, "job_id": "assets-fixture", "actor": "old-author"}, "current-caller")


def run_accepted(jobs):
    call = jobs.launch.call_args
    return assets.run_task(*call.args[1:])


@pytest.mark.parametrize("status", ["queued", "running"])
def test_detail_reports_stored_status_without_replaying(jobs, monkeypatch, status):
    """A dead worker cannot change the authoritative state observed on GET."""
    from management_portal.features.paper import detail as paper_detail
    completed = subprocess.run([sys.executable, "-c", 'import json; from management_common.process.observation import process_identity; print(json.dumps(process_identity()))'], capture_output=True, text=True, check=True)
    owner = json.loads(completed.stdout)
    save(status=status, worker=owner)
    if status == "running":
        from management_portal.features.paper import job_records, state_store
        with state_store.database().transaction() as db:
            assert job_records.claim_now(db, "paper-assets", "assets-fixture", 30)
    before = assets.assets_job_status(PAPER)
    monkeypatch.setattr(paper_detail, "_paper_by_id", lambda _: jobs.paper)
    monkeypatch.setattr(paper_detail, "_paper_public", lambda _: {"has_pdf": True})
    detail = paper_detail.get_paper_detail(PAPER, sections="none")
    assert detail["assets_job"]["status"] == status
    assert detail["assets_job"]["retryable"] is False
    assert assets.assets_job_status(PAPER) == before
    jobs.launch.assert_not_called()
    jobs.refs.assert_not_called()


def test_retry_legacy_task_uses_current_caller_and_deduplicates(jobs):
    save(status="interrupted")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: retry(), range(2)))
    assert sorted(result["reused"] for result in results) == [False, True]
    assert jobs.launch.call_count == 1
    job = assets.assets_job_status(PAPER)
    assert job["actor"] == "current-caller" and job["attempt"] == 1
    assert jobs.launch.call_args.args[1] == job["attempt_id"]
    assert run_accepted(jobs) is None
    jobs.refs.assert_called_once_with({"paper_id": PAPER}, "current-caller")
    jobs.figures.assert_called_once_with({"paper_id": PAPER}, "current-caller")
    assert assets.assets_job_status(PAPER)["status"] == "done"
    assert retry()["reused"] is True
    assert not (jobs.bundle / "text" / "pdf.clean.txt").exists()


def test_live_or_unknown_worker_is_not_replayed(jobs):
    save(worker={"host": "another-host"})
    assert retry()["reused"] is True
    jobs.launch.assert_not_called()


def test_stale_job_and_permission_denial_cannot_write(jobs):
    save()
    before = assets.assets_job_status(PAPER)
    with pytest.raises(PermissionError):
        assets.retry_assets({"paper_id": PAPER, "job_id": "assets-fixture"}, "old-author")
    with pytest.raises(ValueError, match="changed"):
        assets.retry_assets({"paper_id": PAPER, "job_id": "stale"}, "current-caller")
    assert assets.assets_job_status(PAPER) == before
    jobs.launch.assert_not_called()


def test_permission_revoked_while_waiting_stops_extraction(jobs):
    save(status="error")
    retry()
    jobs.allowed.side_effect = lambda *_: set()
    with pytest.raises(PermissionError):
        run_accepted(jobs)
    assert assets.assets_job_status(PAPER)["status"] == "error"
    jobs.refs.assert_not_called()
    jobs.figures.assert_not_called()


def test_replaced_pdf_job_fences_old_attempt_and_callback(jobs):
    save(status="error")
    retry()
    old_call = jobs.launch.call_args
    save(job_id="assets-new-pdf", queued_at=2)
    run_accepted(jobs)
    assets.expire_task(*old_call.args[1:], "late old failure")
    # Even an old record's later mtime cannot select it as the current PDF job.
    assets._update_paper_run_record(PAPER, {"job_id": "assets-fixture", "status": "error"})
    assert assets.assets_job_status(PAPER)["job_id"] == "assets-new-pdf"
    jobs.refs.assert_not_called()


def test_launch_failure_is_visible_and_retryable(jobs):
    save(status="error")
    jobs.launch.side_effect = RuntimeError("cannot create thread")
    with pytest.raises(RuntimeError, match="cannot create thread"):
        retry()


def test_http_retry_checks_auth_read_and_contributor(jobs):
    from management_portal.features.paper.http import PaperHttp
    save()
    auth = {"actor": "current-caller"}
    read = Mock()
    http = PaperHttp(respond=lambda _r, status, body: (status, body), exception_response=None, media_file=None,
                     get_auth=lambda _: auth, authorize=lambda *_: "current-caller", read_json=lambda _: {"paper_id": PAPER, "job_id": "assets-fixture"},
                     read_multipart=None, multipart_limit=None, body_too_large=None, require_resource=read,
                     require_active_actor=None, project_ids=lambda _: [], notify_index=None)
    route = http.post_backend(assets, "retry_assets")
    assert route(None, None, None)[0] == 200
    read.assert_called_once_with(PAPER, "current-caller")
    jobs.allowed.side_effect = lambda *_: set()
    assert route(None, None, None)[0] == 403
    auth.clear()
    assert route(None, None, None)[0] == 401


def test_automatic_enqueue_records_attempt(jobs):
    assets._start_assets_task(PAPER, actor="current-caller")
    job = assets.assets_job_status(PAPER)
    assert job["status"] == "queued"
    assert job["attempt_id"] and job["attempt"] == 1
    assert run_accepted(jobs) is None


def test_migration_expires_legacy_run_once(jobs):
    save(status="running")
    payload = {"paper_id": PAPER, "job_id": "assets-fixture", "legacy": True}
    assets.expire_task("legacy", payload, "deadline")
    assets.expire_task("legacy", payload, "another deadline")
    assert assets.assets_job_status(PAPER)["error"] == "deadline"
    assert not retry()["reused"]
