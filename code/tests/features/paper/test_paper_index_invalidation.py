"""Regression coverage for Paper-owned incremental index sources."""
from management_portal.features.paper import metadata
import json

from unittest.mock import Mock

from management_portal.features.paper import resource_index, reviews, state_store, store

PAPER = "paper_0123456789ab"
REVIEW = "review_abcdef012345"


def test_file_routing_and_package_move(tmp_path, monkeypatch):
    papers = store.PaperStore(tmp_path)
    monkeypatch.setattr(store, "PAPER_STORE", papers)
    package = papers.items_root / "2026" / "sample"
    review_dir = package / "reviews"
    review_dir.mkdir(parents=True)
    manifest = package
    review = review_dir / f"{REVIEW}.md"
    review.touch()
    paper = resource_index.PaperManifestAdapter()
    reviews_adapter = resource_index.PaperReviewAdapter()
    assert paper.owns_path(manifest) and reviews_adapter.owns_path(manifest)
    assert paper.owns_path(package / "summary.md")
    assert not reviews_adapter.owns_path(package / "summary.md")
    assert not paper.owns_path(review) and reviews_adapter.owns_path(review)
    for adapter in (paper, reviews_adapter):
        assert not adapter.owns_path(package / "notes" / "draft.md")
    assert paper.projection_version == "3"
    assert reviews_adapter.projection_version == "2"

    def record(path):
        return {"source": {"path": str(path)}, "resource_id": PAPER}

    monkeypatch.setattr(paper, "_record_for_manifest", record)
    moved = package.with_name("moved")
    previous = [record(manifest)]
    monkeypatch.setattr(papers, "read_manifest", lambda path: {"paper_id": PAPER} if path.is_dir() else {})
    package.rename(moved)
    changes = paper.scan_changes([str(package), str(moved)], previous, {})
    assert list(changes.upserts) == [record(moved)]
    assert not changes.deletes
    monkeypatch.setattr(papers, "read_manifest", lambda path: {})
    assert paper.scan_changes([str(moved)], changes.upserts, {}).deletes == (PAPER,)


def test_database_only_review_edits_and_delete_reconcile(tmp_path, monkeypatch, isolated_portal_case):
    with isolated_portal_case():
        papers = store.PaperStore(tmp_path)
        monkeypatch.setattr(store, "PAPER_STORE", papers)
        review_dir = papers.items_root / "2026" / "sample" / "reviews"
        review_dir.mkdir(parents=True)
        path = review_dir / f"{REVIEW}.md"
        path.write_text(f"---\nreview_id: {REVIEW}\npaper_id: {PAPER}\n---\n# File title\n")
        monkeypatch.setattr(reviews, "_review_markdown_path", lambda row: path)
        monkeypatch.setattr(store, "_paper_by_id", lambda identity: {"id": PAPER, "title": "Paper"})
        adapter = resource_index.PaperReviewAdapter()
        previous, state = adapter.scan()
        state_store.append("reviews", {"review_id": REVIEW, "paper_id": PAPER, "title": "Database title"})
        state_store.merge("reviews", REVIEW, {"title": "Edited"})
        removed = "review_deadbeefabcd"
        old_record = {**previous[0], "resource_id": removed,
                      "source": {"path": str(review_dir / (removed + ".md"))}}
        initial_paths, initial_checkpoint = adapter.reconcile_source_changes({})
        initial = adapter.scan_changes(initial_paths, [*previous, old_record], {})
        assert initial.deletes == (removed,)
        assert initial.upserts[0]["title"] == "Edited"
        assert adapter.reconcile_source_changes(initial_checkpoint) == ([], initial_checkpoint)
        paths, checkpoint = adapter.reconcile_source_changes(state)
        assert paths == [f"paper-review-db:{REVIEW}"]
        updates = adapter.scan_changes(paths, previous, state)
        assert updates.upserts == tuple(adapter.scan()[0])
        assert updates.upserts[0]["title"] == "Edited"
        assert adapter.reconcile_source_changes(checkpoint) == ([], checkpoint)
        state_store.delete("reviews", REVIEW)
        paths, _ = adapter.reconcile_source_changes(checkpoint)
        assert adapter.scan_changes(paths, updates.upserts, checkpoint).upserts == tuple(previous)

        moved = review_dir.parent.with_name("moved")
        review_dir.parent.rename(moved)
        changes = adapter.scan_changes([str(review_dir.parent), str(moved)], previous, {})
        assert changes.upserts == tuple(adapter.scan()[0])
        assert not changes.deletes
        sibling = moved / "reviews" / "review_copy.md"
        sibling.write_text((moved / "reviews" / path.name).read_text())
        assert adapter.scan_changes([str(sibling)], changes.upserts, {}) is None

def test_restart_preserves_snapshot_and_force_rebuilds(tmp_path, monkeypatch, isolated_portal_case):
    from management_portal.society_service.shared import resource_index_refresh
    from management_portal.workbench.integration import resource_index_backend as backend

    with isolated_portal_case():
        papers = store.PaperStore(tmp_path)
        package = papers.items_root / "2026" / "sample"
        directory = package / "reviews"
        directory.mkdir(parents=True)
        metadata.save_manifest(papers.root, package, {
            "paper_id": PAPER, "paper_key": PAPER, "title": "Sample", "source": {"created_at": 100},
            "files": {}, "relations": {},
        }, create=True)
        (directory / f"{REVIEW}.md").write_text(f"---\nreview_id: {REVIEW}\npaper_id: {PAPER}\n---\n# Review\n")
        monkeypatch.setattr(store, "PAPER_STORE", papers)
        monkeypatch.setattr(resource_index_refresh, "SOURCE_CHANGE_MARGIN_SECONDS", 0)
        first = backend.IndexStore()
        adapters = [resource_index.PaperManifestAdapter(), resource_index.PaperReviewAdapter()]
        layer = resource_index_refresh.AdapterLayer(first, adapters, start_worker=False)
        for adapter in adapters:
            layer.refresh_now(adapter.name)
            assert len(first.records_for_adapter(adapter.name)) == 1
        layer.stop()
        reopened = backend.IndexStore()
        layer = resource_index_refresh.AdapterLayer(reopened, adapters, start_worker=False)
        try:
            for adapter in adapters:
                scan = Mock(wraps=adapter.scan)
                monkeypatch.setattr(adapter, "scan", scan)
                assert reopened.adapter_has_snapshot(adapter.name)
                assert not layer.refresh_now(adapter.name)["changed"]
                scan.assert_not_called()
                layer.refresh_now(adapter.name, force=True)
                scan.assert_called_once()
        finally:
            layer.stop()


def test_directory_notification_preserves_path_for_subtree_owners_only(tmp_path):
    from management_portal.resources.index_runtime import ResourceIndexRuntime

    class Layer:
        def __init__(self, store, adapters, **kwargs):
            self.adapters = {adapter.name: adapter for adapter in adapters}
            self.requests = []

        def request_refresh(self, names, *, force, paths=()):
            self.requests.append((list(names), force, list(paths)))
            return names

    legacy = Mock(name="legacy", incremental_directories=False)
    legacy.name = "legacy"
    runtime = ResourceIndexRuntime(store=None, adapters=[resource_index.PaperReviewAdapter(), legacy],
                                   adapter_layer_factory=Layer)
    assert runtime.queue_change(["paper_review", "legacy"], path=str(tmp_path)) == ["paper_review", "legacy"]
    assert runtime.adapter_layer.requests == [
        (["paper_review"], True, [str(tmp_path)]), (["legacy"], True, []),
    ]


def test_restart_replays_db_only_review_update_without_full_scan(tmp_path, monkeypatch, isolated_portal_case):
    from management_portal.society_service.shared import resource_index_refresh
    from management_portal.workbench.integration import resource_index_backend as backend

    with isolated_portal_case():
        papers = store.PaperStore(tmp_path)
        monkeypatch.setattr(store, "PAPER_STORE", papers)
        monkeypatch.setattr(resource_index_refresh, "SOURCE_CHANGE_MARGIN_SECONDS", 0)
        folder = papers.items_root / "2026" / "p" / "reviews"
        folder.mkdir(parents=True)
        path = folder / f"{REVIEW}.md"
        path.write_text(f"---\nreview_id: {REVIEW}\npaper_id: {PAPER}\n---\n# Original\n")
        monkeypatch.setattr(reviews, "_review_markdown_path", lambda row: path)
        monkeypatch.setattr(store, "_paper_by_id", lambda identity: {"id": PAPER, "title": "P"})
        first = backend.IndexStore()
        adapter = resource_index.PaperReviewAdapter()
        layer = resource_index_refresh.AdapterLayer(first, [adapter], start_worker=False)
        layer.refresh_now(adapter.name)
        layer.stop()
        state_store.append("reviews", {"review_id": REVIEW, "paper_id": PAPER, "title": "Changed offline"})
        resumed = backend.IndexStore()
        scan = Mock(side_effect=AssertionError("Unexpected full review scan"))
        monkeypatch.setattr(adapter, "scan", scan)
        layer = resource_index_refresh.AdapterLayer(resumed, [adapter], start_worker=False)
        try:
            assert layer.refresh_now(adapter.name)["incremental"]
            assert resumed.internal_get(REVIEW)["title"] == "Changed offline"
            assert resumed.adapter_source_state(adapter.name)["review_db_revision"] > 0
            assert not layer.refresh_now(adapter.name)["changed"]
            scan.assert_not_called()
        finally:
            layer.stop()
