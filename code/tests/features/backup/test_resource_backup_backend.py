"""Daily-copy status for the signed-in backup page.

:module: operations.runtime
"""
import json
from datetime import datetime, timezone
from types import SimpleNamespace

from management_portal.features.backup import backend


def test_restore_guide_uses_the_configured_resources_own_page(monkeypatch):
    """恢复指南通过统一资源入口打开，文章等资源不再误入知识库。"""
    guide = "article_0123456789ab"
    monkeypatch.setattr(backend, "read_site_config", lambda: {
        "deployment": {"backup": {"restore_guide_resource_id": guide}},
    })
    assert backend.restore_guide()["url"] == f"/r/{guide}"


def test_local_and_cloud_copies_are_independent(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "load", lambda: SimpleNamespace(root=tmp_path))
    monkeypatch.setattr(backend, "utc_now", lambda: datetime(2026, 12, 5, tzinfo=timezone.utc))
    monkeypatch.setattr(backend, "read_site_config", lambda: {})
    (tmp_path / "database-dump-status.json").write_text(json.dumps({
        "last_success_at": "2026-12-03T01:00:00+01:00",
        "last_upload_success_at": "2026-12-02T23:59:59Z",
        "unpublished": "private",
    }))
    report = backend.get_overview("reader")
    assert report["daily_dump"] == {
        "local": {"last_success_at": "2026-12-03T00:00:00Z", "status": "healthy"},
        "cloud": {"last_success_at": "2026-12-02T23:59:59Z", "status": "stale"},
    }
    assert all(value == {"last_success_at": "", "status": "missing"}
               for value in report["daily_files"].values())
    assert report["restore_guide"]["url"] == ""
