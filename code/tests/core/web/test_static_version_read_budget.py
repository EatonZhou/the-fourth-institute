"""Document versioning and serving use only the current source.

:module: platform.core
:design: decision_f25266e5a0e7
:importance: P1
"""
import hashlib
import os

import pytest

from management_common.instance.manifest import load
from management_common.distribution.feature_manifest import Frontend
from management_portal.web import frontend_assets
from management_portal.web import http_static_files as static
from tests.support.portal_response_delivery_test_support import _ResponseHarness


def test_document_resolves_only_matching_roots_and_refreshes_directory(tmp_path, monkeypatch):
    core = tmp_path / "static"
    core.mkdir()
    features = {f"app{i}": Frontend() for i in range(8)}
    for key in features:
        (tmp_path / "features" / key / "static").mkdir(parents=True)
    catalog = frontend_assets.Catalog(tmp_path, features)
    monkeypatch.setattr(static, "ROOT", tmp_path)
    monkeypatch.setattr(frontend_assets, "catalog", lambda root: catalog)
    feature = catalog.static_roots[-1]
    files = [core / f"file{i}.css" for i in range(25)]
    (feature / "styles").mkdir()
    files.append(feature / "styles" / "custom.css")
    for path in files:
        path.write_bytes(b"body{}")
    html = b"".join(b'<link href="/static/' + path.relative_to(
        core if path.parent == core else feature).as_posix().encode() + b'">' for path in files)
    checked, listed = [], []
    existing, listdir = frontend_assets._existing, os.listdir

    def probe(root, name):
        checked.append((root, name))
        return existing(root, name)

    def listing(root):
        listed.append(root)
        return listdir(root)

    monkeypatch.setattr(frontend_assets, "_existing", probe)
    monkeypatch.setattr(os, "listdir", listing)
    before = static._version_static_asset_urls(html)
    assert before.count(b"?portal_v=") == len(files)
    assert len(checked) == len(files)
    assert listed == list(catalog.static_roots)
    (feature / "file0.css").write_bytes(b"new")
    with pytest.raises(ValueError, match="Duplicate static URL"):
        static._version_static_asset_urls(html)
    files[0].unlink()
    assert hashlib.sha256(b"new").hexdigest().encode() in static._version_static_asset_urls(html)
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside")
    (feature / "file0.css").unlink()
    (feature / "file0.css").symlink_to(outside)
    assert static._version_static_asset_urls(html).count(b"?portal_v=") == len(files) - 1
    assert catalog.static("/static/file0.css") is None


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
