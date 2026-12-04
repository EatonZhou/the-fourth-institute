"""Shared test fixtures for paper figure transactions."""

import json
import pytest
from management_portal.features.paper import figure_jobs as paper_figure_jobs, figures as paper_figures, store as paper_store


@pytest.fixture
def figure_store(tmp_path, monkeypatch):
    paper = {"id": "paper_0123456789ab", "_store_root": str(tmp_path), "created_by": "alice"}
    path = tmp_path / "figures.json"
    path.write_text(json.dumps([{"figure_id": "fig-001", "explanation_status": "queued", "generated": [{"generated_id": "gen-one", "status": "queued"}]}]))
    monkeypatch.setattr(paper_store, "_ensure_data_root", lambda: None)
    monkeypatch.setattr(paper_store, "_paper_by_id", lambda identifier: paper)
    monkeypatch.setattr(paper_figures, "_paper_by_id", lambda identifier: paper)
    monkeypatch.setattr(paper_figure_jobs, "_paper_by_id", paper_figures._paper_by_id)
    monkeypatch.setattr(paper_figures, "_figures_json_path", lambda value: path)
    monkeypatch.setattr(paper_figures, "_notify_paper_projection", lambda *args, **kwargs: None)
    return paper, path


def run_figure(figure_store, target, *args, generated_id="", **kwargs):
    """Use the real lease/file transaction boundary with a deterministic worker."""
    from management_portal.features.paper import job_ownership as paper_job_ownership
    from management_portal.features.paper.figure_ownership import FigureAdapter

    paper, _ = figure_store
    adapter = FigureAdapter(paper["id"], "fig-001", generated_id)
    with adapter.locked():
        entry = adapter.entry()
        if not entry.get("task_id"):
            paper_figure_jobs._enqueue_figure(paper["id"], "fig-001", "alice", entry, generated_id)
    results = []
    assert paper_job_ownership.run(adapter.identity, lambda _: results.append(target(*args, **kwargs)), adapter=adapter)
    return results[0]
