"""Publication and usage-report owners rotate only their own runtime artifacts.

:module: operations.deployment
"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import publication_receipts, tfi_development_runtime as runtime
from tests.support.development_runtime_test_support import write_pair


def test_failed_request_retry_and_receipt_rotation(tmp_path, monkeypatch):
    write_pair(tmp_path)
    directory = tmp_path / "runtime"
    directory.mkdir(exist_ok=True)
    commit = "a" * 40
    monkeypatch.setattr(runtime.subprocess, "check_output", lambda *a, **kw: commit)
    monkeypatch.setattr(runtime, "record_release", lambda *a: {"ok": True, "sequence": 8})
    request = directory / ("tfi-pair-publish-" + "f"*32 + ".json")
    receipt = request.with_name(request.stem + "-result.json")
    runtime.write(request, {"commit": commit, "paths": ["code/app.py"], "receipt": str(receipt)})
    inflight = directory / ("tfi-pair-publish-" + "e"*32 + ".json")
    runtime.write(inflight, {"paths": ["other"]})
    unrelated = directory / "tfi-pair-publish-user-result.json"
    unrelated.write_bytes(b"keep")
    for i in range(22):
        runtime.write(directory / f"tfi-pair-publish-{i:032x}-result.json", {"ok": True})

    def fail(*args):
        raise RuntimeError("interrupted")

    monkeypatch.setattr(runtime, "activate", fail)
    with pytest.raises(RuntimeError, match="interrupted"):
        runtime.apply_request(tmp_path, request)
    assert request.exists() and runtime.read(receipt)["error"] == "interrupted"
    monkeypatch.setattr(runtime, "activate", lambda *args: {
        "ok": True, "commit": commit, "health": {"public": {"ok": True, "large": ["details"]}},
        "components": ["web"], "quiesced": []})
    saved_request = request.read_bytes()
    runtime.apply_request(tmp_path, request)
    saved = runtime.read(receipt)
    assert saved["commit"] == saved["requested_commit"] == commit
    assert saved["health"] == {"public": {"ok": True}}
    assert saved["release_event"]["sequence"] == 8 and not request.exists()
    assert len(list(directory.glob("tfi-pair-publish-" + "?"*32 + "-result.json"))) == publication_receipts.RECEIPTS_TO_KEEP
    assert unrelated.read_bytes() == b"keep" and runtime.read(inflight) == {"paths": ["other"]}
    # Crash between receipt replace and request unlink.
    request.write_bytes(saved_request)
    monkeypatch.setattr(runtime, "activate", fail)
    assert runtime.apply_request(tmp_path, request) == saved
    assert not request.exists()


def test_daily_keeps_latest_and_three_report_pairs(tmp_path, monkeypatch):
    from scripts import provider_usage_report as reports
    from scripts.provider_usage_paths import DAILY_REPORTS

    monkeypatch.setattr(reports, "record_path", lambda _: tmp_path)
    monkeypatch.setattr(reports, "current_instance", lambda: SimpleNamespace(reference=str))
    monkeypatch.setattr(reports, "markdown", lambda report: str(report["generated_at"]))
    (tmp_path / "attachment.md").write_text("keep")
    history = [reports.write_report({"accounts": [], "generated_at": str(i)}, DAILY_REPORTS) for i in range(5)]
    for i, entry in enumerate(history):
        assert all(Path(p).is_file() == (i >= 2) for p in entry.values())
    manifest = json.loads((tmp_path / "latest-manifest.json").read_text())
    assert manifest["artifacts"] == history[-1]
    for ext, path in history[-1].items():
        assert (tmp_path / ("latest." + ext)).read_bytes() == Path(path).read_bytes()
    assert (tmp_path / "attachment.md").read_text() == "keep"
