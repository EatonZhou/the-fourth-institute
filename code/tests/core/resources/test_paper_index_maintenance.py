"""Paper projection maintenance and observation on the disposable index.

:module: resource.service
"""
import json
import os
import time

import pytest

from management_portal.features.paper import store as papers
from management_portal.features.paper.resource_index import PaperManifestAdapter
from management_portal.resources.resource_index_adapters import CORE_FINGERPRINT_SALT
from management_portal.resources.resource_index_records import ChangeSet, resource_record
from management_portal.society_service.shared.resource_index_refresh import AdapterLayer
from management_portal.society_service.shared.resource_index_store import IndexStore
from scripts import measure_paper_index_refresh as observation
from scripts.migrate_resource_index_projections import migrate


def test_index_migration_preserves_rows_and_rolls_back_on_missing_source(tmp_path, monkeypatch):
    library = papers.PaperStore(tmp_path / "papers")
    monkeypatch.setattr(papers, "PAPER_STORE", library)
    index = IndexStore()
    records, manifests = [], []
    for n in (1, 2):
        rid = f"paper_{n:012d}"
        path = library.items_root / "2026" / rid
        path.mkdir(parents=True)
        (path / "analysis.md").write_text("Analyse Straße")
        document = {"paper_id": rid, "title": rid, "files": {"analysis": "analysis.md"}}
        manifests.append((path, document))
        records.append(resource_record(resource_id=rid, resource_type="paper", title=rid,
                                       path=path, adapter="paper"))
    first, second = manifests
    papers.metadata.save_manifest(library.root, *first, create=True)
    index.apply(ChangeSet(adapter="paper", upserts=tuple(records), source_state={
        "projection_code_fingerprint": CORE_FINGERPRINT_SALT, "fingerprint": "old", "keep": 1,
    }))

    def snapshot():
        with index.database.readonly_snapshot() as conn:
            rows = conn.execute("SELECT record_json FROM resource_index_records ORDER BY resource_id").fetchall()
            state = conn.execute("SELECT status_json FROM resource_index_adapters WHERE adapter='paper'").fetchone()
            return [row["record_json"] for row in rows], state["status_json"]

    monkeypatch.setattr("management_portal.society_service.shared.resource_index_store.readable_flags",
                        lambda rows, actor: [True] * len(rows))

    def search(keyword):
        return index.query(actor="alice", resource_types=["paper"], paper_rows={"keyword": keyword})["resources"]

    before, status = snapshot()
    assert not search(records[0]["resource_id"])
    with pytest.raises(ValueError, match="Missing authoritative"):
        migrate(index.database, apply=True)
    assert snapshot() == (before, status)
    papers.metadata.save_manifest(library.root, *second, create=True)
    check = migrate(index.database)
    assert check["paper_rows"] == 2 and check["opaque_checkpoints"] == ["paper"]
    assert snapshot() == (before, status)
    assert migrate(index.database, apply=True) == {**check, "apply": True}
    after, current = snapshot()
    for row in after:
        assert "analyse strasse" in row.pop("_paper_keyword_text")
    assert after == before
    assert {row["resource_id"] for row in search("Straße")} == {r["resource_id"] for r in records}
    assert current["source_state"] == {
        k: v for k, v in status["source_state"].items() if k not in ("projection_code_fingerprint", "fingerprint")
    }
    assert migrate(index.database, apply=True) == {"apply": True, "paper_rows": 0, "opaque_checkpoints": []}


def test_periodic_observation_measures_the_scheduled_paper_check(tmp_path, monkeypatch, capsys):
    from management_portal.notifications.content_files import RegisteredFileEvents
    from tests.support.runtime_configuration_support import configure_runtime

    benchmark = os.environ.get("PAPER_INDEX_MEASURE_SECONDS")
    interval = float(benchmark) if benchmark else .25
    paper_count = 256 if benchmark else 2
    library = papers.PaperStore(tmp_path / "papers")
    library.ensure()
    monkeypatch.setattr(papers, "PAPER_STORE", library)
    for n in range(paper_count):
        rid = f"paper_{n:012x}"
        package = library.items_root / "2026" / rid
        package.mkdir(parents=True)
        papers.metadata.save_manifest(library.root, package, {"paper_id": rid, "title": rid}, create=True)
    configure_runtime(watch_filesystem=bool(benchmark))
    article = tmp_path / "article"
    (article / "files").mkdir(parents=True)
    start = time.monotonic()
    layer = AdapterLayer(IndexStore(), [PaperManifestAdapter()], reconcile_seconds=interval, merge_seconds=0)
    content = None
    try:
        if benchmark:
            content = RegisteredFileEvents({"article"}, lambda types: [("article_0123456789ab", article)])
        assert layer.wait(timeout=120)
        assert len(layer.store.records_for_adapter("paper")) == paper_count
        deadline = time.monotonic() + interval + 30
        while time.monotonic() < deadline:
            lines = capsys.readouterr().err.splitlines()
            reports = [line for line in lines if line.startswith(observation.PERIODIC)]
            if reports:
                break
            time.sleep(.05)
        assert reports
        if content:
            watcher = content.status()
            assert watcher["ready"] and (watcher["watch_count"] or watcher["scan_roots"]), watcher
        elapsed = time.monotonic() - start
        observed_us = int(time.time() * 1_000_000)
        if benchmark:
            assert layer.wait(["paper"], timeout=120)
            full = layer.refresh_now("paper", force=True)
            assert full["scanned"] and not full.get("incremental")
    finally:
        if content:
            content.stop()
        layer.stop()
    result = observation.summarize([{"MESSAGE": reports[-1], "__REALTIME_TIMESTAMP": str(observed_us),
                                     "_PID": str(os.getpid())}])
    assert result["population"] == "periodic"
    assert result["count"] == 1 and result["median_run_seconds"] >= 0
    sample = result["samples"][0]
    assert sample["ok"] and not sample["forced"]
    assert isinstance(sample["scanned"], bool) and isinstance(sample["incremental"], bool)
    if benchmark:
        print(json.dumps({"paper_count": paper_count, "interval": interval, "elapsed": elapsed,
                          "content_watch_count": watcher["watch_count"], "scan_roots": watcher["scan_roots"],
                          "periodic": sample, "full_projection_seconds": full["duration_ms"] / 1000}))
