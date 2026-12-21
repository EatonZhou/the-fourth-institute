'Bounded Paper reads and paper-scoped cleanup, using synthetic data only.\n\n:design: decision_528bf9985705\n\n:feature: workbench\n\n:module: workflow.paper'

from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock

import pytest
from tests.support.permission_test_support import Fact, permissions  # noqa: F401

from management_portal.features.paper import detail as paper_detail, resources as paper_resources, state_store as paper_state_store, store as paper_store


@pytest.mark.parametrize("limit", [0, 20, 120_000])
def test_text_preview_bounds_the_read_and_preserves_unicode(tmp_path, monkeypatch, limit):
    path = tmp_path / "analysis.md"
    raw = ("论文🙂\r\n" * 40_000).encode() + b"\xffend"
    path.write_bytes(raw)
    expected = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")[:limit]
    original_open = Path.open
    sizes = []

    class MeasuredReader:
        def __init__(self, stream):
            self.stream = stream

        def read(self, size=-1):
            sizes.append(size)
            return self.stream.read(size)

    @contextmanager
    def measured_open(target, *args, **kwargs):
        with original_open(target, *args, **kwargs) as stream:
            yield MeasuredReader(stream) if target == path else stream

    monkeypatch.setattr(Path, "open", measured_open)
    assert paper_store._read_text_preview(path, limit=limit) == expected
    assert sizes and all(0 <= size <= limit for size in sizes), sizes


def test_text_preview_preserves_missing_and_invalid_utf8_behavior(tmp_path):
    assert paper_store._read_text_preview(None) == ""
    assert paper_store._read_text_preview(tmp_path / "missing") == ""
    path = tmp_path / "summary.md"
    path.write_bytes(b"a\xffb")
    assert paper_store._read_text_preview(path, limit=2) == "a\ufffd"


def test_detail_loads_figures_only_when_requested(monkeypatch):
    paper = {"id": "paper_0123456789ab", "has_pdf": False,
             "has_analysis": False, "has_summary": False}
    monkeypatch.setattr(paper_detail, "_paper_by_id", lambda _: paper)
    monkeypatch.setattr(paper_detail, "assets_job_status", lambda _: {})
    observed = []

    def figures(_paper):
        observed.append(_paper["id"])
        return [{"figure_id": "figure_0123456789ab", "index": 1,
                 "explanation_status": "running"}]

    monkeypatch.setattr(paper_detail, "_load_figures", figures)
    monkeypatch.setattr(paper_detail, "_figure_public", lambda item, _paper_id: item)
    result = paper_detail.get_paper_detail(paper["id"], sections="none")
    assert result["loaded_sections"] == [] and observed == []
    result = paper_detail.get_paper_detail(paper["id"], sections="figures")
    assert result["figures"][0]["explanation_status"] == "running"
    assert observed == [paper["id"]]


def test_record_removal_checks_current_contributor_on_actual_paper(permissions):
    from management_portal.features.paper import notes, page_access

    target = "paper_0123456789ab"
    permissions.users("alice", category="intern")
    permissions.place(Fact("project", "Lab"), Fact("paper", target, {"project": "Lab"}))
    permissions.grant("alice", target, "@read")
    paper_state_store.append("notes", {"note_id": "note-example", "paper_id": target})
    assert page_access.readable_papers("alice", [{"id": target}]) == [{"id": target}]
    with pytest.raises(PermissionError):
        notes.delete_note({"note_id": "note-example"}, "alice")
    assert paper_state_store.get("notes", "note-example")["paper_id"] == target
    permissions.grant("alice", target, "@write")
    page_access.require_update("alice", target)
    permissions.deny("alice", target, "@read")
    assert page_access.readable_papers("alice", [{"id": target}]) == []


def test_record_mutations_require_stored_paper_and_rollback_failed_note(monkeypatch, tmp_path):
    from management_portal import permission_system
    from management_portal.features.paper import notes, reviews, state_store

    paper = "paper_0123456789ab"
    other = "paper_000000000000"
    grants = {other}
    monkeypatch.setattr(permission_system, "permitted_ids", lambda *args: grants)
    for kind, rid, remove in (("note", "note-fixture", notes.delete_note),
                              ("review", "review_0123456789ab", reviews.delete_review_from_page)):
        key = kind + "_id"
        state_store.append(kind + "s", {key: rid, "paper_id": paper})
        for payload in ({key: rid}, {key: rid, "paper_id": other}):
            with pytest.raises(PermissionError):
                remove(payload, "alice")
        grants.add(paper)
        with pytest.raises(ValueError, match="another paper"):
            remove({key: rid, "paper_id": other}, "alice")
        assert state_store.get(kind + "s", rid)["paper_id"] == paper
        grants.remove(paper)
    grants.add(paper)
    monkeypatch.setattr(notes, "_all_papers", lambda: pytest.fail("library scan"))
    monkeypatch.setattr(notes, "_paper_by_id", lambda pid: {"id": pid})
    monkeypatch.setattr(notes, "_paper_store_file", lambda *_: tmp_path / "notes")
    (tmp_path / "notes").write_text("cannot make a directory")
    with pytest.raises(OSError):
        notes.create_note({"paper_id": paper, "body": "example"}, "alice")
    assert [n["note_id"] for n in state_store.records("notes")] == ["note-fixture"]


def test_delete_queries_only_target_reviews_and_preserves_other_paper(monkeypatch, isolated_portal_case):
    from management_portal.workbench import resource_lifecycle

    with isolated_portal_case():
        target, other = "paper_0123456789ab", "paper_abcdef012345"
        own_review, other_review = "review_0123456789ab", "review_abcdef012345"
        for paper_id, review_id in [(target, own_review), (other, other_review)]:
            paper_state_store.append("reviews", {"review_id": review_id, "paper_id": paper_id,
                                                   "raw_response": "synthetic review " * 1000})
        calls = []
        records = paper_state_store.records

        def measured_records(kind, *, paper_id=None):
            calls.append((kind, paper_id))
            return records(kind, paper_id=paper_id)

        monkeypatch.setattr(paper_state_store, "records", measured_records)
        monkeypatch.setattr(paper_resources, "_paper_by_id", lambda _: {"id": target, "title": "Synthetic"})
        deletion = Mock(return_value={"paper_id": target})
        releases = Mock(return_value=[])
        monkeypatch.setattr(paper_resources.PAPER_STORE, "delete_paper", deletion)
        monkeypatch.setattr(resource_lifecycle, "finish_resource_releases", releases)
        monkeypatch.setattr(paper_resources, "_announce_review_changes", lambda: None)
        result = paper_resources.delete_paper({"paper_id": target}, "synthetic-actor")
        assert result["deleted"] is True
        deletion.assert_called_once_with(target, actor="synthetic-actor", projection_ids=[own_review])
        releases.assert_called_once_with([target, own_review])
        assert paper_state_store.get("reviews", own_review) is None
        assert paper_state_store.get("reviews", other_review)["paper_id"] == other
        assert calls == [("reviews", target)], "deleting one Paper must not load the entire review library"
