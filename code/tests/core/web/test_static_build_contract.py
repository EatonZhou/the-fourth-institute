"""Public exposure and module graph ownership at the build boundary.

:module: platform.core
:profiles: local.fixture
:risk: no-external-side-effects
"""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from management_portal.web import http_static_files as static


def test_public_exposure_does_not_follow_new_script_group_dependencies(tmp_path):
    # Use a subprocess so changing the graph cannot affect the shared test worker.
    import shutil
    root = Path(__file__).resolve().parents[3]
    target = tmp_path / 'code'
    shutil.copytree(root, target, ignore=shutil.ignore_patterns('__pycache__', '.git', '.pytest_cache', 'node_modules'))
    script = """
import json
from management_portal.web import http_static_files as s
print(json.dumps(sorted((r.path, r.match) for r in s.routes() if r.phase == 'public')))
"""
    def routes():
        return subprocess.check_output([sys.executable, '-c', script], cwd=target, text=True)
    before = routes()
    entry = target / 'management_portal/static/portal_workbench.mjs'
    entry.write_text('import "./unreviewed_private.js";\n' + entry.read_text())
    (entry.parent / 'unreviewed_private.js').write_text('window.privateOnly = true;')
    assert routes() == before


def test_document_uses_built_graph_not_source_import_parsing(tmp_path, monkeypatch):
    from scripts.build_portal_module_graph import output
    monkeypatch.setattr(static, 'ROOT', tmp_path)
    assets = tmp_path / 'static'
    assets.mkdir()
    module = assets / 'entry.mjs'
    module.write_text('import {value} from "./child.js";\nwindow.result = value;')
    (assets / 'child.js').write_text('export const value = 7;')
    manifest, data = output(tmp_path, {})
    manifest.parent.mkdir(exist_ok=True)
    manifest.write_bytes(data)
    rendered = static._version_static_asset_urls(b'<head><script type="module" src="/static/entry.mjs"></script></head>')
    assert b'/static/child.js?portal_v=sha256-' in rendered
    module.write_text('import "./changed.js";')
    # A changed dependency graph must be rebuilt, not silently inferred by Web.
    import pytest
    with pytest.raises(ValueError, match='build'):
        static._version_static_asset_urls(b'<head><script type="module" src="/static/entry.mjs"></script></head>')


def test_graph_contains_only_shipped_assets_and_current_dictionaries(tmp_path):
    from scripts.build_portal_module_graph import output

    files = {
        'static/main.mjs': b'export const main = true;',
        'features/demo/page/view.mjs': b'export const view = true;',
        'features/demo/static/extra.js': b'window.extra = true;',
        'features/demo/node_modules/dev.js': b'window.dev = true;',
        'static/translations/stale.js': b'window.stale = true;',
    }
    for name, data in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    current = b'window.dictionary = true;'
    _, graph = output(tmp_path, {tmp_path / 'static/translations/current.js': current})
    expected = [files[key] for key in ('static/main.mjs', 'features/demo/page/view.mjs',
                                      'features/demo/static/extra.js')]
    assert set(json.loads(graph)['modules']) == {
        'sha256-' + hashlib.sha256(data).hexdigest() for data in [*expected, current]
    }
