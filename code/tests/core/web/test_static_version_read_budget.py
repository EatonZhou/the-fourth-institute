"""Document versioning and serving use only the current source.

:module: platform.core
:design: decision_f25266e5a0e7
:importance: P1
"""
import hashlib
from management_common.instance.manifest import load
from management_portal.web import http_static_files as static
from tests.support.portal_response_delivery_test_support import _ResponseHarness


def test_document_does_not_store_assets_or_serve_a_previous_workers_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(static, "ROOT", tmp_path)
    asset = tmp_path / "static/app.js"
    asset.parent.mkdir()
    asset.write_bytes(b"old script")
    digest = hashlib.sha256(asset.read_bytes()).hexdigest()
    path_hash = hashlib.sha256(str(asset.resolve()).encode()).hexdigest()
    legacy = load().directory("cache") / "portal-static-versions" / f"{path_hash}-{digest}.asset"
    url = f"/static/app.js?portal_v=sha256-{digest}"
    assert url.encode() in static._version_static_asset_urls(b'<script src="/static/app.js"></script>')
    assert not legacy.exists()
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_bytes(asset.read_bytes())
    asset.write_bytes(b"new script")
    for path in (asset, tmp_path / "static/other.js"):
        if path != asset:
            path.write_bytes(b"another script")
        request = _ResponseHarness()
        request.path = url.replace("app.js", path.name)
        request.headers["If-None-Match"] = "*"
        static._serve_static_file(request, path, "application/javascript")
        assert request.status == 409 and request.response_headers["Cache-Control"] == "no-store"
