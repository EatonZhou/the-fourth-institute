import pytest
from management_portal.features.paper import figures
from management_common.tasks import store as business_tasks_store
@pytest.mark.parametrize("kind", ["explanation", "draft"])
def test_explicit_retry_launches_saved_figure_receipt(kind, isolated_portal_case, monkeypatch):
    from management_portal.features.paper import figure_jobs
    with isolated_portal_case() as root:
        paper = {"id": "paper_0123456789ab", "_store_root": str(root)}
        receipt = {"resident_id": "resident_original", "input_message_id": "msg_original"}
        figure = {"figure_id": "f", "explanation_status": "error", "explanation_invocation": receipt,
                  "generated": [{"generated_id": "original", "request": "edit", "status": "error",
                                 "invocation": receipt}]}
        monkeypatch.setattr(figures, "_notify_paper_projection", lambda *a, **k: None)
        monkeypatch.setattr(figure_jobs, "_paper_by_id", lambda pid: paper)
        figures._write_figures(paper, [figure])
        business_tasks_store.install()
        start = figure_jobs.start_figure_explanation if kind == "explanation" else figure_jobs.start_figure_draft
        payload = {"paper_id": paper["id"], "figure_id": "f", "request": "edit"}
        assert start(payload, "caller")["status"] == "queued"
        assert start(payload, "caller")["status"] == "queued"
        with business_tasks_store.database().read() as conn:
            row, = conn.execute("SELECT task_id,payload FROM tasks WHERE kind='paper-figure'")
        saved, = figures._load_figures(paper)
        operation = saved if kind == "explanation" else saved["generated"][0]
        assert operation["task_id"] == row["task_id"]
        assert row["payload"]["actor"] == "caller"
        assert operation["_job_execution"]["stages"]["figure"]["receipt"] == receipt
