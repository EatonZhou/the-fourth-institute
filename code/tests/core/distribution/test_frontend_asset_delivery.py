"""Generated frontend files enter deployments, never the source index.

:module: operations.deployment
:profiles: local.fixture
:risk: no-external-side-effects
"""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

from management_common.frontend_assets import prepare
from tests.support import publication_worktree_test_support as workflow


@pytest.fixture
def publication():
    case = workflow.WorkflowHarness(methodName='runTest')
    case.setUp()
    root = case.work / 'code'
    (case.work / '.gitignore').write_text('/dependencies/\n')
    (root / '.gitignore').write_text('generated.js\n')
    (root / 'source.txt').write_text('committed')
    (root / 'scripts/build_frontend_assets.py').write_text(
        'from pathlib import Path\nr=Path(__file__).resolve().parents[1]\n'
        's=(r/"source.txt").read_text()\n'
        'assert s != "broken", "build refused"\n'
        '(r/"generated.js").write_text(s)\n')
    workflow.dev.git(case.work, 'add', 'code', '.gitignore')
    workflow.dev.git(case.work, 'commit', '-m', 'asset fixture')
    try:
        yield case
    finally:
        case.doCleanups()


def test_publish_builds_committed_release_and_live_dev_without_tracking_outputs(publication):
    case = publication
    (case.work / 'code/source.txt').write_text('unselected live edit')
    (case.work / 'file').write_text('selected change')
    case.publish('assets', push=False, paths=('file',))
    assert (case.root / 'code/generated.js').read_text() == 'committed'
    assert (case.work / 'code/generated.js').read_text() == 'unselected live edit'
    assert 'generated.js' not in workflow.dev.git(case.work, 'ls-files')
    case.publish('next all', push=False, all_files=True)
    assert 'generated.js' not in workflow.dev.git(case.work, 'ls-files')
    assert (case.root / 'code/generated.js').read_text() == 'unselected live edit'


@pytest.mark.parametrize('already_committed', [False, True])
def test_generation_failure_blocks_commit_fast_forward_push_and_activation(publication, monkeypatch, already_committed):
    case = publication
    (case.work / 'code/source.txt').write_text('broken')
    if already_committed:
        workflow.dev.git(case.work, 'add', 'code/source.txt')
        workflow.dev.git(case.work, 'commit', '-m', 'broken ancestor')
    head = workflow.dev.git(case.work, 'rev-parse', 'HEAD')
    release = workflow.dev.git(case.root, 'rev-parse', 'HEAD')
    called = []
    monkeypatch.setattr('scripts.tfi_development_runtime.request_activation', lambda *a, **kw: called.append('activate'))
    with pytest.raises(subprocess.CalledProcessError):
        case.publish('must refuse', push=True, activate=True,
                     paths=() if already_committed else ('code/source.txt',))
    assert workflow.dev.git(case.work, 'rev-parse', 'HEAD') == head
    assert workflow.dev.git(case.root, 'rev-parse', 'HEAD') == release
    assert called == []
    assert not (case.root / 'code/generated.js').exists()


@pytest.fixture
def source(tmp_path):
    root = tmp_path / 'source'
    (root / 'scripts').mkdir(parents=True)
    shutil.copyfile((Path(__file__).resolve().parents[3] / 'scripts/build_frontend_assets.py'), root / 'scripts/build_frontend_assets.py')
    shutil.copyfile((Path(__file__).resolve().parents[3] / 'scripts/build_portal_module_graph.py'), root / 'scripts/build_portal_module_graph.py')
    scanner = Path('management_common/frontend_module_edges.py')
    (root / scanner.parent).mkdir()
    shutil.copyfile(Path(__file__).resolve().parents[3] / scanner, root / scanner)
    (root / 'scripts/build_portal_translations.py').write_text(
        'from pathlib import Path\nROOT=Path(__file__).resolve().parents[1]\n'
        'OUTPUT=ROOT/"static/translations.js"\n'
        'def build(): return (ROOT/"translations.txt").read_text()\n')
    (root / 'translations.txt').write_text('translation source')
    (root / 'scripts/portal_translation_bundles.py').write_text(
        'def outputs(root): return {root/"static/language.js": b"language slice"}\n'
        'def prune(root, expected, *, check): pass\n')
    (root / 'scripts/build_portal_classic_scripts.py').write_text(
        'from pathlib import Path\nROOT=Path(__file__).resolve().parents[1]\n'
        'def generated_files(): return {ROOT/"static/classic.js": (ROOT/"module.txt").read_text()}\n')
    (root / 'module.txt').write_text('window.fixturePage = "current module";')
    (root / 'vendor.js').write_bytes(b'vendored input')
    (root / 'scripts/frontend_asset_copies.json').write_text(json.dumps([
        {'source': 'vendor.js', 'output': 'static/generated.js'},
        {'source': 'missing-paper.js', 'output': 'management_portal/features/paper/reader_app/zotero_prototype/fixture.js'}]))
    (root / '.gitignore').write_text('static/\n')
    (root / 'config').mkdir()
    (root / 'config/distribution.json').write_text('{"features": []}')
    for name in ['LICENSE', 'NOTICE', 'THIRD_PARTY_NOTICES.md', 'scripts/install_tfi_release', 'scripts/tfi_release_install.py']:
        (root/name).write_text('# fixture\n')
    workflow.dev.git(root, 'init', '-q')
    workflow.dev.git(root, 'add', '.')
    return root


def test_package_check_rejects_stale_module_graph(source):
    entry = source / 'management_portal/static/entry.mjs'
    entry.parent.mkdir(parents=True)
    entry.write_text('export const value = 1;')
    prepare(source)
    check = [sys.executable, str(source / 'scripts/build_frontend_assets.py'), '--without-paper', '--check']
    subprocess.run(check, cwd=source, check=True, capture_output=True)
    entry.write_text('export const value = 2;')
    stale = subprocess.run(check, cwd=source, capture_output=True, text=True)
    assert stale.returncode != 0
    assert 'Generated asset missing or stale: management_portal/web/module_graph.json' in stale.stderr


def test_real_generator_honors_feature_slice_and_propagates_vendor_failure(source):
    prepare(source)
    assert (source/'static/generated.js').read_bytes() == b'vendored input'
    assert (source/'static/generated.js').stat().st_mode & 0o777 == 0o644
    assert not (source/'management_portal/features/paper/reader_app').exists()
    (source/'vendor.js').write_bytes(b'updated vendored input')
    prepare(source)
    assert (source/'static/generated.js').read_bytes() == b'updated vendored input'
    (source/'vendor.js').unlink()
    with pytest.raises(subprocess.CalledProcessError):
        prepare(source)


def test_vendored_copy_stays_within_the_selected_code(source, tmp_path):
    outside = tmp_path / 'outside.js'
    outside.write_text('another directory')
    vendor = source / 'vendor.js'
    vendor.unlink()
    vendor.symlink_to(outside)
    with pytest.raises(subprocess.CalledProcessError):
        prepare(source)


@pytest.mark.parametrize('with_paper', [False, True])
def test_tracked_classic_bridge_is_rebuilt_and_promoted(source, tmp_path, with_paper):
    from scripts.portal_frontend_assets import prepared_snapshot, install_generated
    # A real selected source checkout, with a stale bridge still tracked.
    copies = source/'scripts/frontend_asset_copies.json'
    copies.write_text(json.dumps([json.loads(copies.read_text())[0]]))
    (source/'config/distribution.json').write_text(json.dumps({'features':['paper'] if with_paper else []}))
    (source/'static').mkdir(exist_ok=True)
    (source/'static/classic.js').write_text('window.fixturePage = "stale bridge";')
    workflow.dev.git(source, 'add', '.')
    workflow.dev.git(source, 'add', '-f', 'static/classic.js')
    workflow.dev.git(source, '-c', 'user.name=fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-m', 'tracked stale bridge')
    destination = tmp_path/'deployment'
    with prepared_snapshot(source, 'HEAD', code_directory='.') as snapshot:
        code, generated = snapshot
        assert (code/'static/classic.js').read_text() == 'window.fixturePage = "current module";'
        assert Path('static/classic.js') in generated
        install_generated(snapshot, destination)
    assert (destination/'static/classic.js').read_text() == 'window.fixturePage = "current module";'
    assert (source/'static/classic.js').read_text() == 'window.fixturePage = "stale bridge";'


def test_export_inventory_and_installer_include_generated_bytes(source, tmp_path, monkeypatch):
    from tests.support.instance_test_support import select_instance
    select_instance(monkeypatch, tmp_path / 'instance')
    from management_portal.distribution import engineering
    from scripts.tfi_release_install import validate_engineering
    monkeypatch.setattr('management_portal.distribution.core_skills.export_core_skills', lambda *a, **kw: {})
    destination = tmp_path/'export'
    result = engineering.generate(source_root=source, destination=destination, snapshot={},
                                  resolved={'features': []}, database_sql='SELECT 1;')
    rows = {r['path']:r for r in result['inventory']}
    assert rows['code/static/generated.js']['sha256'] == hashlib.sha256(b'vendored input').hexdigest()
    assert rows['code/static/translations.js']['size'] == len(b'translation source')
    assert rows['code/static/language.js']['size'] == len(b'language slice')
    validate_engineering(destination/'manifest.json')
    assert not (source/'static/generated.js').exists()
    (source/'vendor.js').unlink()
    failed = tmp_path/'invalid'
    with pytest.raises(subprocess.CalledProcessError):
        engineering.generate(source_root=source, destination=failed, snapshot={}, resolved={'features': []}, database_sql='')
    assert not (failed/'manifest.json').exists()


def test_web_build_failure_precedes_server_start(monkeypatch):
    from management_portal.web import web_server
    called = []
    def fail(code):
        called.append('build')
        raise ValueError('asset generation failed')
    monkeypatch.setattr(web_server, 'prepare', fail)
    monkeypatch.setattr(web_server.PortalWebServer, 'run', lambda self: called.append('serve'))
    with pytest.raises(ValueError, match='asset generation'):
        web_server.main(['--host', '127.0.0.1', '--port', '19000'])
    assert called == ['build']


@pytest.mark.parametrize('platform', ['windows', 'macos'])
@pytest.mark.parametrize('broken', [False, True])
def test_native_packaging_generates_before_inventory_and_never_continues_after_failure(source, tmp_path, monkeypatch, platform, broken):
    import importlib
    from scripts import desktop_package
    native = importlib.import_module('scripts.' + platform + '.build')
    repo = tmp_path / 'repo'
    repo.mkdir()
    source.rename(repo/'code')
    if broken:
        (repo/'code/vendor.js').unlink()
    inventory_calls = []
    class InventoryReached(Exception): pass
    def inspect(code):
        inventory_calls.append(code)
        assert (code/'static/generated.js').read_bytes() == b'vendored input'
        raise InventoryReached
    monkeypatch.setattr(desktop_package, 'source_inventory', inspect)
    monkeypatch.setattr(desktop_package, 'public_seed', lambda _: tmp_path)
    if platform == 'windows':
        call = lambda: native.stage(repo, tmp_path/'stage', tmp_path/'unused.tar')
    else:
        monkeypatch.setattr(native, 'identify_host', lambda: {'platform':'macos', 'architecture':'arm64'})
        runtime = repo/'code/scripts/macos/runtime.json'
        runtime.parent.mkdir(parents=True)
        runtime.write_text(json.dumps({'arm64':{'url':'unused','size':0,'sha256':hashlib.sha256(b'').hexdigest()}}))
        output = tmp_path/'output'
        (output/'cache').mkdir(parents=True)
        (output/'cache/python.tar.gz').touch()
        call = lambda: native.build(repo, output)
    with pytest.raises(subprocess.CalledProcessError if broken else InventoryReached):
        call()
    assert bool(inventory_calls) is (not broken)


def test_web_prepares_assets_before_accepting_requests(monkeypatch):
    from management_portal.web import web_server
    calls = []
    monkeypatch.setattr(web_server, 'prepare', lambda code: calls.append(('build', code)))
    monkeypatch.setattr(web_server.PortalWebServer, 'run', lambda self: calls.append(('serve', self.config.port)))
    web_server.main(['--host', '127.0.0.1', '--port', '19000'])
    assert [call[0] for call in calls] == ['build', 'serve']


def test_failed_materialization_reports_advanced_commit_without_push_or_activation(publication, monkeypatch):
    case = publication
    def fail(*args):
        raise OSError('cannot materialize')
    monkeypatch.setattr('scripts.portal_frontend_assets.install_generated', fail)
    calls = []
    monkeypatch.setattr('scripts.tfi_development_runtime.request_activation', lambda *a, **kw: calls.append('activate'))
    with pytest.raises(OSError) as error:
        case.publish('materialization failure', push=True, activate=True)
    assert error.value.publication_report['release_advanced'] is True
    assert error.value.publication_report['stage'] == 'frontend_install'
    assert error.value.publication_report['push']['ok'] is False
    assert calls == []


def test_successful_publication_pushes_sources_after_materializing_release(publication, tmp_path, monkeypatch):
    case = publication
    remote = tmp_path / 'remote.git'
    workflow.dev.git(case.root, 'init', '--bare', str(remote))
    workflow.dev.git(case.root, 'remote', 'set-url', 'origin', str(remote))
    original = workflow.dev.git
    def observe(root, *args):
        if args[0] == 'push':
            assert (case.root / 'code/generated.js').read_text() == 'committed'
        return original(root, *args)
    monkeypatch.setattr(workflow.dev, 'git', observe)
    result = case.publish('publish prepared assets', push=True)
    assert result['push']['ok']
    assert original(remote, 'rev-parse', 'main') == result['commit']
    assert 'generated.js' not in original(remote, 'ls-tree', '-r', '--name-only', 'main')
