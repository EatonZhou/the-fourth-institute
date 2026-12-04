"""Minimal public seed delivery. :module: delivery.services"""
from pathlib import Path
import json
import shutil
import sys
import zipfile
import pytest
from management_common import instance_seed
REPO = Path(__file__).resolve().parents[4]

@pytest.fixture
def source(tmp_path):
    root = tmp_path / 'repository'
    shutil.copytree(REPO / instance_seed.SOURCE, root / instance_seed.SOURCE)
    (root / 'code/config').mkdir(parents=True)
    shutil.copyfile(REPO / 'code/config/distribution.json', root / 'code/config/distribution.json')
    return root

def test_build_is_reproducible_and_has_only_declared_content(source, tmp_path):
    first = instance_seed.build(source, tmp_path / 'one')
    second = instance_seed.build(source, tmp_path / 'two')
    assert instance_seed.inventory(first) == instance_seed.inventory(second)
    spec = json.loads((first / 'manifest.json').read_text())
    assert spec['inventory'] == [r for r in instance_seed.inventory(first) if r['path'] != 'manifest.json']
    assert (first / 'database/distribution.sql').read_text() == instance_seed.SQL
    assert all(r['path'].endswith('.md') or r['path'] in {'database/distribution.sql','data/projects/元胞自动机研究/workspace/lenia_demo.py'} for r in spec['inventory'])
    fixture = json.loads((source / instance_seed.SOURCE / 'fixture.json').read_text())
    expected = {Path(row['path']).relative_to('knowledge') for row in fixture['knowledge']}
    knowledge = first / 'data/projects/AI员工/knowledge_base'
    assert expected and {path.relative_to(knowledge) for path in knowledge.rglob('*') if path.is_file()} == expected
    assert not any(value.startswith('flow:') for value in spec['engineering']['features'])
    import re
    assert not re.search(r'(?:fbi|lineage|resident|event_source)_[0-9a-f]{12}', json.dumps(spec['engineering']))

@pytest.mark.parametrize('damage', ['extra', 'missing_identity', 'missing', 'symlink', 'duplicate_identity'])
def test_invalid_source_preserves_previous_seed(source, tmp_path, damage):
    destination = instance_seed.build(source, tmp_path / 'published')
    before = instance_seed.inventory(destination)
    fixture = json.loads((source / instance_seed.SOURCE / 'fixture.json').read_text())
    path = source / instance_seed.SOURCE / fixture['knowledge'][0]['path']
    if damage == 'extra':
        (source / instance_seed.SOURCE / 'export.pdf').write_text('unreviewed data')
    elif damage == 'missing_identity':
        path.write_text('unreviewed change')
    elif damage == 'missing':
        path.unlink()
    elif damage == 'duplicate_identity':
        duplicate = path.with_name('duplicate.md')
        duplicate.write_bytes(path.read_bytes())
        fixture['knowledge'].append({'path': duplicate.relative_to(source / instance_seed.SOURCE).as_posix()})
        (source / instance_seed.SOURCE / 'fixture.json').write_text(json.dumps(fixture))
    else:
        path.unlink(); path.symlink_to(tmp_path / 'secret')
    with pytest.raises(ValueError):
        instance_seed.build(source, destination)
    assert instance_seed.inventory(destination) == before

@pytest.mark.parametrize('legacy', [False, True])
def test_seed_publishes_edited_knowledge_without_refreshing_a_checksum(source, tmp_path, legacy):
    root = source / instance_seed.SOURCE
    fixture_path = root / 'fixture.json'
    fixture = json.loads(fixture_path.read_text())
    if legacy:
        fixture['schema'] = 'tfi.minimal-seed-source.v1'
        for row in fixture['knowledge'] + fixture['examples']:
            row['sha256'] = '0' * 64
        fixture_path.write_text(json.dumps(fixture))
    relative = Path(fixture['knowledge'][0]['path'])
    path = root / relative
    path.write_text(path.read_text() + '\nReviewed edit.\n')
    output = instance_seed.build(source, tmp_path / 'published')
    copy = output / 'data/projects' / fixture['knowledge_project'] / 'knowledge_base' / relative.relative_to('knowledge')
    assert copy.read_bytes() == path.read_bytes()


def test_desktop_archives_filter_optional_project(source, tmp_path):
    from scripts.desktop_package import bundle_seed
    from scripts.tfi_seed_selection import plan
    seed = instance_seed.build(source, tmp_path / 'seed')
    spec = json.loads((seed / 'manifest.json').read_text())
    manifest, sql, excluded = plan(seed, spec['engineering'], include_examples=False)
    assert sql is None and excluded == {'data/projects/元胞自动机研究'}
    assert [p['id'] for p in manifest['minimal_seed']['projects']] == ['AI员工']
    for include in (True, False):
        archive = tmp_path / f'{include}.zip'
        bundle_seed(seed, archive, include_examples=include)
        with zipfile.ZipFile(archive) as contents:
            assert ('data/projects/元胞自动机研究/summary.md' in contents.namelist()) == include
            assert contents.testzip() is None
            assert set(contents.namelist()) == {'manifest.json'} | {
                row['path'] for row in json.loads(contents.read('manifest.json'))['inventory']}

def test_installer_initializes_seed_before_freeze(monkeypatch, tmp_path):
    from scripts import tfi_release_install as installer
    calls = []
    path = tmp_path / 'manifest.json'
    manifest = {'run_id': 'minimal', 'minimal_seed': {'schema': 'fixture'}}
    path.write_text(json.dumps(manifest))
    def child(instance, script, *arguments):
        calls.append(arguments[0])
        return json.dumps({'passed': True, 'violations': {}, 'work_dispatched': False})
    monkeypatch.setattr(installer, 'code_child', child)
    installer.initialize_features(object(), path, manifest)
    assert calls == ['initialize-seed', 'verify-frozen', 'initialize']

def test_real_engineering_package_and_integrity(tmp_path):
    from management_common.code_environment import source_inventory
    from tests.support.engineering_bundle_test_support import build_bundle
    from scripts.desktop_package import bundle_engineering
    from scripts.tfi_release_install import validate_engineering
    bundle = build_bundle(tmp_path, include_examples=False, target_platforms=['linux'],
                          omit_generated_copies=True)
    manifest, _ = validate_engineering(bundle / 'manifest.json')
    assert source_inventory(tmp_path / 'source/code') == source_inventory(bundle / manifest['code']['path'])
    assert len(manifest['minimal_seed']['projects']) == 1
    archive = tmp_path / 'release.zip'
    bundle_engineering(bundle, archive)
    with zipfile.ZipFile(archive) as zipped:
        assert zipped.testzip() is None
        assert set(zipped.namelist()) == {'manifest.json'} | {r['path'] for r in manifest['inventory']}
        assert not any('/agents/' in n or n.endswith('.pdf') for n in zipped.namelist() if n.startswith('data/'))
        assert 'code/management_portal/distribution/seed_site.py' in zipped.namelist()
        assert 'code/management_portal/static/minimal_installation.js' in zipped.namelist()
        # A Git-only source tree must ship materialized assets before inventory,
        # rather than relying on a Web process to repair the installed bundle.
        copies = json.loads(zipped.read('code/scripts/frontend_asset_copies.json'))
        assert all('code/' + item['output'] in zipped.namelist() for item in copies)
        from management_portal.web.script_groups import classic_source
        for name in ('portal_resident_service',):
            native = zipped.read(f'code/management_portal/static/{name}.mjs').decode()
            assert zipped.read(f'code/management_portal/static/{name}.js').decode() == classic_source(native)
    target = bundle / 'data/projects/AI员工/summary.md'
    original = target.read_bytes()
    try:
        target.write_text('modified')
        with pytest.raises(ValueError):
            validate_engineering(bundle / 'manifest.json')
    finally:
        target.write_bytes(original)

def test_publication_uses_git_snapshot_and_blocks_tracked_exports(source, tmp_path):
    import subprocess
    from scripts.portal_seed_build import prepared_seed, install_generated
    # Only the build owner and its pure target catalog are needed by the seed.
    common = source / 'code/management_common'
    common.mkdir()
    (common / 'distribution').mkdir()
    for name in ('instance_seed.py', 'distribution/targets.py'):
        shutil.copyfile(REPO / 'code/management_common' / name, common / name)
    def git(*args):
        return subprocess.check_output(['git', *args], cwd=source).decode().strip()
    git('init', '-q')
    git('add', '.')
    git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'minimal source')
    reference = git('rev-parse', 'HEAD')
    original = (source / instance_seed.SOURCE / 'fixture.json').read_bytes()
    (source / instance_seed.SOURCE / 'fixture.json').write_text('invalid concurrent worktree edit')
    with prepared_seed(source, reference) as seed:
        assert (seed / 'manifest.json').is_file()
        install_generated(seed, tmp_path / 'release')
    installed = instance_seed.inventory(tmp_path / 'release' / instance_seed.OUTPUT)
    git('add', '.')
    with pytest.raises(subprocess.CalledProcessError):
        with prepared_seed(source, git('write-tree')):
            pass
    assert installed == instance_seed.inventory(tmp_path / 'release' / instance_seed.OUTPUT)
    (source / instance_seed.SOURCE / 'fixture.json').write_bytes(original)
    (source / instance_seed.OUTPUT).mkdir(parents=True)
    (source / instance_seed.OUTPUT / 'distribution.sql').write_text('must not enter Git')
    git('add', '.')
    with pytest.raises(ValueError, match='must not be committed'):
        with prepared_seed(source, git('write-tree')):
            pass

@pytest.mark.parametrize('target', ['source', 'instance'])
def test_generation_never_replaces_source_or_instance(source, tmp_path, target):
    destination = source / instance_seed.SOURCE if target == 'source' else tmp_path / 'instance'
    if target == 'instance':
        destination.mkdir()
        (destination / 'instance.json').write_text('{}')
    before = instance_seed.inventory(destination)
    with pytest.raises(ValueError, match='cannot replace source or an installed instance'):
        instance_seed.build(source, destination)
    assert instance_seed.inventory(destination) == before


def test_initialization_refuses_an_unrelated_instance():
    from types import SimpleNamespace
    from management_portal.distribution.seed_initialization import initialize
    manifest = {'run_id': 'new', 'minimal_seed': {
        'schema': 'tfi.minimal-seed.v1', 'source_sha256': '0' * 64, 'projects': []}}
    with pytest.raises(ValueError, match='does not belong'):
        initialize(manifest, SimpleNamespace(document={'seed_version': 'existing'}))


def test_optional_example_executes_without_external_data(source, tmp_path):
    import subprocess
    root = instance_seed.build(source, tmp_path / 'example')
    program = root / 'data/projects/元胞自动机研究/workspace/lenia_demo.py'
    result = subprocess.check_output([sys.executable, str(program), '--steps', '2', '--size', '12'], text=True)
    grid = json.loads(result)
    assert len(grid['cells']) == 12 and all(len(row) == 12 for row in grid['cells'])
    assert grid['mass'] > 0 and all(0 <= x <= 1 for row in grid['cells'] for x in row)
    base = instance_seed.build(source, tmp_path / 'base', include_examples=False)
    assert not (base / 'data/projects/元胞自动机研究').exists()
