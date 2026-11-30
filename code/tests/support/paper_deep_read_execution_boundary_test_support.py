"""Shared test fixtures for paper deep read execution boundary."""

from __future__ import annotations
from contextlib import nullcontext
from management_portal.features.paper import reading_jobs as paper_reading_jobs


def _result(message: str = "# Analysis\n\n" + paper_reading_jobs.DEEP_READ_HEADINGS) -> dict:
    return {
        "resident_id": "resident_deepread01",
        "message_id": "msg_deepread01",
        "lineage_id": "lineage_deepread01",
        "message": message,
        "usage": {"model": "test-model"},
    }


def _install_job(monkeypatch, tmp_path, state: dict) -> None:
    monkeypatch.setattr(
        paper_reading_jobs,
        "_latest_deep_read_job",
        lambda **_kwargs: dict(state),
    )
    monkeypatch.setattr(
        paper_reading_jobs,
        "_set_deep_read_job",
        lambda _job_id, patch: state.update(patch) or dict(state),
    )
    monkeypatch.setattr(
        paper_reading_jobs,
        "get_paper_detail",
        lambda _paper_id, **_kwargs: {
            "paper": {"id": state["paper_id"], "title": "Paper"}
        },
    )
    # PDF admission and ownership are separate integration boundaries. Keep
    # this unit fixture focused on role delivery / artifact validation.
    monkeypatch.setattr(paper_reading_jobs, "_paper_public", lambda _paper: {"has_pdf": True})
    monkeypatch.setattr(paper_reading_jobs.paper_job_ownership, "fenced_write", lambda _job_id: nullcontext())
    monkeypatch.setattr(
        paper_reading_jobs,
        "_local_pdf_for_paper",
        lambda _paper: tmp_path / "paper.pdf",
    )
    monkeypatch.setattr(
        paper_reading_jobs,
        "_extract_pdf_text",
        lambda *_args, **_kwargs: "paper text " * 200,
    )
    monkeypatch.setattr(
        paper_reading_jobs,
        "_write_analysis_file",
        lambda *_args: tmp_path / "analysis.md",
    )
    monkeypatch.setattr(
        paper_reading_jobs,
        "_update_paper_fields",
        lambda *_args, **_kwargs: {},
    )
