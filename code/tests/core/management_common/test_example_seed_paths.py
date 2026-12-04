"""Generated public seed layout, preserved Design bodies and exported-data exclusion.

:module: operations.deployment
:design: decision_d88306d0bd17
"""
import json
from pathlib import Path
import pytest
from management_common.instance_seed import digest, inventory, SOURCE, SQL
from tests.fixtures.published_seed import published_seed

@pytest.fixture
def seed():
    with published_seed() as root:
        yield root


def test_seed_designs_preserve_formal_bodies(seed):
    decisions = list((seed / 'data/projects/AI员工/knowledge_base/decision').glob('*.md'))
    fixture = Path(__file__).resolve().parents[4] / SOURCE / 'fixture.json'
    if fixture.is_file():
        declared = json.loads(fixture.read_text(encoding='utf-8'))['knowledge']
        expected = {Path(row['path']).name: (fixture.parent / row['path']).read_bytes()
                    for row in declared if Path(row['path']).parent == Path('knowledge/decision')}
        actual = {path.name: path.read_bytes() for path in decisions}
    else:
        declared = json.loads((seed / 'manifest.json').read_text(encoding='utf-8'))['inventory']
        decision_dir = Path('data/projects/AI员工/knowledge_base/decision')
        expected = {Path(row['path']).name: row['sha256'] for row in declared
                    if Path(row['path']).parent == decision_dir}
        actual = {path.name: digest(path.read_bytes()) for path in decisions}
    assert expected
    assert actual == expected
    text = '\n'.join(p.read_text() for p in decisions)
    for obsolete in ('retired_identities', 'retired_identity_boundary',
                     'resident_workspace_retirement', 'PORTAL_PULSE_ROOT', ':lifecycle: retired'):
        assert obsolete not in text


def test_inventory_and_area_paths(seed):
    manifest = json.loads((seed / 'manifest.json').read_text())
    assert [r for r in inventory(seed) if r['path'] != 'manifest.json'] == manifest['inventory']
    assert manifest['engineering']['files'] == {'projects': 'data/projects'}
    assert max(len(row['path']) for row in manifest['inventory']) <= 220
    for project in manifest['engineering']['minimal_seed']['projects']:
        assert (seed / 'data/projects' / project['id'] / 'summary.md').is_file()


def test_no_exported_control_history_or_runtime_artifacts(seed):
    assert (seed / 'database/distribution.sql').read_text() == SQL
    files = [p.relative_to(seed).as_posix() for p in seed.rglob('*') if p.is_file()]
    assert not any('/agents/' in p or p.endswith('.pdf') or '/projection_applications/' in p for p in files)
    manifest = json.loads((seed / 'manifest.json').read_text())['engineering']
    assert 'selection_snapshot' not in manifest
    assert all(not f.startswith('flow:') for f in manifest['features'])
