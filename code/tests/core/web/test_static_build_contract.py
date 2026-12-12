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
import pytest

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


def test_document_uses_built_graph_and_resolves_edits_before_rebuild(tmp_path, monkeypatch):
    from scripts.build_portal_module_graph import output

    monkeypatch.setattr(static, 'ROOT', tmp_path)
    assets = tmp_path / 'static'
    assets.mkdir()
    module = assets / 'entry.mjs'
    module.write_text('import {value} from "./child.js";')
    (assets / 'child.js').write_text('export const value = 7;')
    manifest, original_graph = output(tmp_path, {})
    manifest.parent.mkdir()
    manifest.write_bytes(original_graph)
    html = b'<head><script type="module" src="/static/entry.mjs"></script></head>'

    def unexpected_scan(_source):
        raise AssertionError('a current graph already supplies these edges')

    with monkeypatch.context() as patch:
        patch.setattr(static, 'scan_module_edges', unexpected_scan)
        assert b'/static/child.js?portal_v=sha256-' in static._version_static_asset_urls(html)

    module.write_text('import "./changed.js";')
    (assets / 'changed.js').write_text('import "./style.css";\nexport const load = () => import("/static/lazy.mjs");')
    (assets / 'style.css').write_text('/* import("/static/unrelated.js") */')
    (assets / 'unrelated.js').write_text('window.unrelated = true;')
    (assets / 'lazy.mjs').write_text('export {value} from "./leaf.js";')
    (assets / 'leaf.js').write_text('export const value = 8;')

    rendered = static._version_static_asset_urls(html)
    assert b'/static/child.js' not in rendered
    assert b'/static/unrelated.js' not in rendered
    for name in ('entry.mjs', 'changed.js', 'lazy.mjs', 'leaf.js', 'style.css'):
        digest = hashlib.sha256((assets / name).read_bytes()).hexdigest()
        assert f'/static/{name}?portal_v=sha256-{digest}'.encode() in rendered
    assert manifest.read_bytes() == original_graph

    _, rebuilt = output(tmp_path, {})
    manifest.write_bytes(rebuilt)
    with monkeypatch.context() as patch:
        patch.setattr(static, 'scan_module_edges', unexpected_scan)
        assert static._version_static_asset_urls(html) == rendered


@pytest.mark.parametrize("name", ["chat_workspace", "portal_workbench", "portal_workspace_surface", "lineage_workbench"])
def test_private_bundle_matches_inputs_and_keeps_delayed_imports(tmp_path, name):
    """只合并匹配的私有模块，外部新增引用和源文件变化均可恢复原图。"""
    from scripts.build_portal_module_graph import output

    source = Path(__file__).resolve().parents[3] / 'management_portal'
    artifact = f'web/{name}_bundle.mjs'
    bundle = (source / artifact).read_bytes()
    header, _, payload = bundle.partition(b'\n')
    meta = json.loads(header.removeprefix(b'// Portal '))
    entry, files = meta['entry'], meta['inputs']
    private = files.keys() - {entry}
    assert private
    assert not any(route.phase == "public" and route.path == '/' + entry for route in static.routes())
    for filename in [*files, artifact]:
        target = tmp_path / filename
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_bytes((source / filename).read_bytes())

    graph = json.loads(output(tmp_path, {})[1])
    code = graph['documents']['inline'][entry].encode()
    assert code == payload
    digest = 'sha256-' + hashlib.sha256(code).hexdigest()
    assert graph['documents']['files'][entry] == digest
    edges = graph['modules'][digest]
    if name == 'chat_workspace':
        assert './portal_ui_primitives.js' in edges['imports']
        assert '/static/chat_workspace_forward_dialog.mjs' in edges['dynamic']
    if name == 'lineage_workbench':
        assert './lineage_workbench_controller.mjs' in edges['imports']
        assert '/static/portal_code_editor.mjs' in edges['dynamic']
    assert private.isdisjoint(graph['documents']['inline'])
    assert private <= graph['documents']['files'].keys()
    changed = tmp_path / min(private)
    consumer = tmp_path / 'static/peer.mjs'
    consumer.write_text(f'import "./{changed.name}";')
    shared = json.loads(output(tmp_path, {})[1])['documents']
    assert shared['inline'][entry].encode() == (source / entry).read_bytes()
    assert private <= shared['inline'].keys()
    consumer.unlink()
    changed.write_bytes(changed.read_bytes() + b'\n// source edit')
    fallback = json.loads(output(tmp_path, {})[1])['documents']
    assert fallback['inline'][entry].encode() == (source / entry).read_bytes()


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
