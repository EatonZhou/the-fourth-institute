"""PostgreSQL cutover, recovery, and projection of registered Paper packages.

:module: workflow.paper
:design: decision_528bf9985705
"""
import json

import pytest

from management_portal.features.paper import metadata, resource_index, store
from scripts.migrate_paper_metadata import migrate

PAPER = "paper_aabbccddeeff"


def package(root):
    directory = root / "items/2026/sample"
    for folder in ("figures", "refs", "runs", "attachments"):
        (directory / folder).mkdir(parents=True)
    manifest = {"paper_id": PAPER, "schema": "dirtybase.paper.v1", "title": "Old",
                "fingerprints": ["title:old"], "files": {"pdf": "paper.pdf", "figures": "figures/figures.json"}}
    (directory / "manifest.json").write_text(json.dumps(manifest))
    (directory / "paper.pdf").write_bytes(b"%PDF-1.7")
    (directory / "attachments/manifest.json").write_bytes(b"not Paper metadata")
    (directory / "summary.usage.json").write_text('{"input_tokens":3}')
    (directory / "refs/references.json").write_text('[{"title":"Reference"}]')
    base = "figure_explain_sample_12345678"
    receipt = {"resident_id": "r", "input_message_id": "m"}
    (directory / "runs" / (base + ".events.jsonl")).write_text(json.dumps(receipt))
    (directory / "runs" / (base + ".stderr.txt")).touch()
    usage = {**receipt, "events_path": "/old/runs/" + base + ".events.jsonl",
             "stderr_path": "/old/runs/" + base + ".stderr.txt"}
    (directory / "runs/figure_explain_extra_abcd1234.events.jsonl").write_text('{}\n{}\n')
    (directory / "runs/figure_explain_extra_abcd1234.stderr.txt").write_text("real diagnostic")
    (directory / "figures/figures.json").write_text(json.dumps([{"figure_id": "one", "explanation_usage": usage}]))
    cache = root / "_index"
    cache.mkdir()
    (cache / "ccf_catalog_v7.json").write_text('{"rows":[]}')
    (cache / "manifests.json").write_text(json.dumps({PAPER: "items/2026/sample/manifest.json"}))
    return directory, {PAPER: {"directories": [{"path": str(directory)}]}}


def test_validate_import_verify_cleanup(tmp_path):
    directory, owners = package(tmp_path)
    source = directory / "manifest.json"
    files = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert migrate(tmp_path, owners)["duplicate_receipt"] == 1
    assert not metadata.lookup(tmp_path, identity=PAPER)
    migrate(tmp_path, owners, "apply")
    migrate(tmp_path, owners, "apply")
    assert all(p.read_bytes() == data for p, data in files.items())
    assert metadata.lookup(tmp_path, identity=PAPER)["schema"] == "tfi.paper"
    assert metadata.read("usage", directory / "summary.md") == {"input_tokens": 3}
    assert metadata.read("figures", directory)[0]["explanation_usage"] == {"resident_id": "r", "input_message_id": "m"}
    assert metadata.matches(tmp_path, ["title:old"])[0][0] == PAPER
    source.write_text(source.read_text().replace("Old", "Edited"))
    for mode in ("apply", "cleanup"):
        with pytest.raises(ValueError, match="conflicting"):
            migrate(tmp_path, owners, mode)
    assert all(p.exists() for p in files)
    source.write_bytes(files[source])
    report = migrate(tmp_path, owners, "cleanup")
    assert report["removed"] == report["eligible"]
    assert migrate(tmp_path, owners, "cleanup")["eligible"] == 0
    assert not source.exists()
    assert not (directory / "figures/figures.json").exists()
    assert (directory / "paper.pdf").read_bytes() == b"%PDF-1.7"
    assert (directory / "attachments/manifest.json").read_bytes() == b"not Paper metadata"
    assert (directory / "runs/figure_explain_extra_abcd1234.stderr.txt").read_text() == "real diagnostic"
    assert (directory / "runs/figure_explain_extra_abcd1234.events.jsonl").exists()


def test_reject_link_rolls_back_entire_library(tmp_path):
    directory, owners = package(tmp_path)
    path = directory / "figures/figures.json"
    path.unlink()
    path.symlink_to(directory / "refs/references.json")
    with pytest.raises(ValueError, match="redirected"):
        migrate(tmp_path, owners, "apply")
    assert not metadata.lookup(tmp_path, identity=PAPER)
    assert not metadata.read("refs", directory)
    assert (directory / "manifest.json").is_file()


def test_database_changes_reach_both_catalogs(tmp_path, monkeypatch):
    library = store.PaperStore(tmp_path)
    monkeypatch.setattr(store, "PAPER_STORE", library)
    directory = tmp_path / "items/2026/sample"
    directory.mkdir(parents=True)
    manifest = {"paper_id": PAPER, "title": "First", "fingerprints": ["title:first"]}
    metadata.save_manifest(tmp_path, directory, manifest, create=True)
    adapters = (resource_index.PaperManifestAdapter(), resource_index.PaperReviewAdapter())
    cursors = [adapter.reconcile_source_changes({})[1] for adapter in adapters]
    manifest.update(title="Second", fingerprints=["title:second"])
    metadata.save_manifest(tmp_path, directory, manifest)
    for adapter, cursor in zip(adapters, cursors):
        paths, next_cursor = adapter.reconcile_source_changes(cursor)
        assert str(directory) in paths
        assert not adapter.reconcile_source_changes(next_cursor)[0]
    assert not metadata.matches(tmp_path, ["title:first"])
    assert metadata.matches(tmp_path, ["title:second"])
    assert not list(directory.iterdir())
