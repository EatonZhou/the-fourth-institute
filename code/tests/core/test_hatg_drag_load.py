"""Native HATG asset recovery and incremental Function Block drag geometry.

:module: lineage.hatg
"""
import os
import subprocess
from pathlib import Path


def _browser_case(name, **env):
    result = subprocess.run(
        ["node", str(Path(__file__).with_name("javascript") / name)],
        env={**os.environ, **env}, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    print(result.stdout.strip())


def test_native_assets_recover_from_download_failure():
    _browser_case("hatg_asset_retry.browser.cjs")


def test_drag_updates_only_affected_function_block_boundaries():
    _browser_case("hatg_boundary_drag.browser.cjs")


def test_workshop_loader_uses_rendered_lazy_graph(tmp_path):
    from management_portal.web import http_static_files, script_groups

    # Keep the production shell and graph. The test opens the panel explicitly.
    shell = (http_static_files.ROOT / "web/templates/template_workshop.html").read_text()
    shell = shell.replace("/static/template_workshop_page.mjs", "/static/portal_template_workshop_loader.mjs")
    html = tmp_path / "workshop.html"
    html.write_bytes(http_static_files._version_static_asset_urls(script_groups.expand_document(shell).encode()))
    _browser_case("template_workshop_module.browser.cjs", WORKSHOP_FIXTURE_HTML=str(html))


def test_lazy_dependencies_come_from_loader_declarations(tmp_path, monkeypatch):
    import json
    from html.parser import HTMLParser
    from management_portal.web import http_static_files

    class Scripts(HTMLParser):
        def __init__(self):
            super().__init__()
            self.payloads = {}
            self.key = None

        def handle_starttag(self, tag, attrs):
            if tag == "script":
                self.key = dict(attrs).get("id")

        def handle_endtag(self, tag):
            if tag == "script":
                self.key = None

        def handle_data(self, data):
            if self.key:
                self.payloads[self.key] = json.loads(data)

    static = tmp_path / "static"
    static.mkdir()
    stale = "/static/decoy.js"
    (static / "decoy.js").write_text("")
    tags = []
    expected = {}
    for name in ("portal_hatg_loader", "portal_template_workshop_loader"):
        sidecar = f"/static/{name}.entry.json"
        declaration = {"entry": f"/static/{name}_new.js", "styles": [f"/static/{name}.css"]}
        expected[sidecar] = declaration
        (tmp_path / sidecar.lstrip("/")).write_text(json.dumps(declaration))
        for path in [declaration["entry"], *declaration["styles"]]:
            (tmp_path / path.lstrip("/")).touch()
        for ext in ("js", "mjs"):
            path = f"/static/{name}.{ext}"
            (tmp_path / path.lstrip("/")).write_text(f'loadModule("{stale}"); import("{stale}");')
            tags.append(f'<script src="{path}"></script>')
    monkeypatch.setattr(http_static_files, "ROOT", tmp_path)
    def fixture_asset(path):
        file = tmp_path / path.lstrip("/")
        return file if file.is_file() else None

    monkeypatch.setattr(http_static_files, "_static_fallback_file", fixture_asset)
    rendered = http_static_files._version_static_asset_urls(("<head>" + "".join(tags) + "</head>").encode())
    scripts = Scripts()
    scripts.feed(rendered.decode())
    assert scripts.payloads["portalLazyEntries"] == expected
    graphs = scripts.payloads["portalLazyModuleGraphs"]
    versions = scripts.payloads["portalStaticAssetVersions"]
    assert graphs == {decl["entry"]: [decl["entry"]] for decl in expected.values()}
    assert all(path in versions for decl in expected.values() for path in decl["styles"])
    assert stale not in versions
