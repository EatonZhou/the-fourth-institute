"""Build a public installation seed from reviewed source fixtures, never a live instance.

The output is ordinary deployment data. Git contains only source/fixture.json
and its declared knowledge/example sources; database schemas come from domain owners at
installation, not a database export frozen in the repository.
"""
from pathlib import Path
import hashlib
import json
import re
import shutil
import tempfile

SOURCE = 'instance/example_instance/source'
OUTPUT = 'instance/example_instance/seed'
SQL = '-- Empty installation. Domain owners initialize their current schemas.\nSELECT 1;\n'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def document(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def regular_files(root):
    for path in sorted(root.rglob('*')):
        if path.is_symlink():
            raise ValueError('Seed files must be regular: ' + str(path))
        if path.is_file():
            yield path
        elif not path.is_dir():
            raise ValueError('Seed files must be regular: ' + str(path))


def inventory(root):
    rows = []
    for path in regular_files(root):
        data = path.read_bytes()
        rows.append({'path': path.relative_to(root).as_posix(), 'sha256': digest(data), 'size': len(data)})
    return rows


def read_source(repo):
    source = Path(repo) / SOURCE
    if source.is_symlink() or not source.resolve().is_relative_to(Path(repo).resolve()):
        raise ValueError('Seed source must be a regular directory')
    fixture = json.loads((source / 'fixture.json').read_text(encoding='utf-8'))
    if set(fixture) != {'schema', 'projects', 'knowledge_project', 'knowledge', 'examples'} or fixture['schema'] not in ('tfi.minimal-seed-source.v1', 'tfi.minimal-seed-source.v2'):
        raise ValueError('Unsupported minimal seed fixture')
    ids = []
    for project in fixture['projects']:
        identity = project['id']
        if (set(project) != {'id', 'description', 'optional'} or not isinstance(identity, str)
                or not re.fullmatch(r'[\w.@+-]{1,80}', identity) or identity in {'.', '..'}
                or type(project['optional']) is not bool or identity in ids):
            raise ValueError('Invalid seed project')
        ids.append(identity)
    if fixture['knowledge_project'] not in [p['id'] for p in fixture['projects'] if not p['optional']]:
        raise ValueError('Knowledge must belong to a required seed project')
    legacy_fields = {'sha256'} if fixture['schema'] == 'tfi.minimal-seed-source.v1' else set()
    expected = {'fixture.json'}
    for row in fixture['knowledge']:
        path = Path(row['path'])
        if (set(row) != {'path'} | legacy_fields or path.parts[:1] != ('knowledge',)
                or '..' in path.parts or path.suffix != '.md' or row['path'] in expected):
            raise ValueError('Invalid knowledge source')
        expected.add(row['path'])
    example_targets = set()
    for row in fixture['examples']:
        path, destination = Path(row['path']), Path(row['destination'])
        if (set(row) != {'path', 'project', 'destination'} | legacy_fields or path.parts[:1] != ('examples',)
                or '..' in path.parts or path.suffix not in {'.md','.py'} or row['path'] in expected
                or destination.is_absolute() or '..' in destination.parts
                or destination.parts[:1] != ('workspace',)
                or row['project'] not in [p['id'] for p in fixture['projects'] if p['optional']]):
            raise ValueError('Invalid optional example source')
        target = (row['project'], destination.as_posix())
        if target in example_targets:
            raise ValueError('Duplicate optional example destination')
        example_targets.add(target)
        expected.add(row['path'])
    actual = {path.relative_to(source).as_posix() for path in regular_files(source)}
    if actual != expected:
        raise ValueError('Undeclared or missing seed source content')
    knowledge_ids = set()
    for row in fixture['knowledge']:
        text = (source / row['path']).read_text(encoding='utf-8')
        match = re.search(r'^kb_id: ([a-z_]+_[0-9a-f]{12})\s*$', text, re.MULTILINE)
        if not match or match[1] in knowledge_ids:
            raise ValueError('Missing or duplicate seed knowledge identity')
        knowledge_ids.add(match[1])
    return source, fixture


def build(repo, destination, *, include_examples=True):
    """Validate all inputs before replacing only the caller's generated output."""
    from .distribution.targets import resolve_targets
    source, fixture = read_source(repo)
    destination = Path(destination)
    if (source.resolve().is_relative_to(destination.resolve())
            or destination.resolve().is_relative_to(source.resolve())
            or (destination / 'instance.json').exists()):
        raise ValueError('Seed output cannot replace source or an installed instance')
    if destination.is_symlink() or any(p.is_symlink() for p in destination.parents):
        raise ValueError('Generated seed destination cannot be a symlink')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.seed-', dir=destination.parent) as temporary:
        tree = Path(temporary) / 'seed'
        tree.mkdir()
        projects = [p for p in fixture['projects'] if include_examples or not p['optional']]
        for project in projects:
            path = tree / 'data/projects' / project['id']
            path.mkdir(parents=True)
            (path / 'summary.md').write_text('# ' + project['id'] + '\n\n' + project['description'] + '\n', encoding='utf-8')
        for row in fixture['knowledge']:
            target = tree / 'data/projects' / fixture['knowledge_project'] / 'knowledge_base' / Path(row['path']).relative_to('knowledge')
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / row['path'], target)
        for row in fixture['examples']:
            if row['project'] not in [p['id'] for p in projects]:
                continue
            target = tree / 'data/projects' / row['project'] / row['destination']
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / row['path'], target)
        (tree / 'database').mkdir()
        (tree / 'database/distribution.sql').write_text(SQL, encoding='utf-8')
        configuration = json.loads((Path(repo) / 'code/config/distribution.json').read_text(encoding='utf-8'))
        features = [value for value in configuration['features'] if not value.startswith('flow:')]
        # Build the transport inventory once, from the bytes actually shipped.
        files = inventory(tree)
        sql_digest = next(row['sha256'] for row in files if row['path'] == 'database/distribution.sql')
        engineering = {
            'schema': 'tfi.release-engineering.v1',
            'supervisor_resident_id': '',
            'database': {'path': 'database/distribution.sql', 'format': 'postgresql-sql', 'sha256': sql_digest},
            'files': {'projects': 'data/projects'},
            'features': features, 'unresolved': [], 'include_examples': include_examples,
            'directory_mappings': [{'placeholder': '${code_root}', 'root': 'code_root', 'path': '.'}],
            'external_requirements': [{'kind': 'backend_role', 'role': 'default', 'status': 'needs_configuration'}],
            'history_freeze': {'event_sources_paused': True},
            'feature_resolution': configuration['feature_resolution'],
            **resolve_targets({'target_platforms': ['linux', 'windows', 'macos']}, features),
        }
        source_digest = digest(json.dumps([engineering, projects, files], sort_keys=True).encode())
        engineering['minimal_seed'] = {'schema': 'tfi.minimal-seed.v1', 'source_sha256': source_digest, 'projects': projects}
        engineering['run_id'] = 'minimal-' + source_digest[:24]
        document(tree / 'manifest.json', {'schema': 'tfi.instance-seed.v1', 'engineering': engineering, 'inventory': files})
        # Destination is a disposable build/Release artifact, never an instance.
        previous = Path(temporary) / 'previous'
        if destination.exists():
            destination.rename(previous)
        try:
            tree.rename(destination)
        except BaseException:
            if previous.exists():
                previous.rename(destination)
            raise
    return destination


def prepare(repo):
    """Source checkout generates; an installed distribution uses its frozen seed."""
    repo = Path(repo)
    if (repo / SOURCE).exists():
        return build(repo, repo / '.build/minimal-seed')
    return repo / OUTPUT


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('repository', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    build(args.repository, args.destination)
