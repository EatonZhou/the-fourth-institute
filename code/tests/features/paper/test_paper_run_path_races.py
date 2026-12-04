"""Run history survives removal of its bundle and never follows a replaced directory.

:module: workflow.paper
"""
from management_portal.features.paper import store as paper_store


def test_history_survives_deleted_bundle_with_foreign_runs_directory(tmp_path):
    root = tmp_path / "paper"
    root.mkdir()
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (root / "runs").symlink_to(foreign, target_is_directory=True)
    store = paper_store.PaperStore(root)
    job = {"paper_id":"p", "job_id":"summary-1", "kind":"summary","status":"done","step":"saved"}
    store.write_run_record(job)
    (root / "runs").unlink()
    root.rmdir()
    saved = paper_store._paper_run_record_by_job_id("p","summary-1")
    assert saved["status"] == "done" and saved["step"] == "saved"
    assert not root.exists() and not list(foreign.iterdir())
