#!/usr/bin/env python3
"""Verify the example seed and assemble an installation bundle from shared code."""
import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent / 'code'))
from management_common.code_environment import GENERATED_CODE_DIRECTORIES
from management_common.frontend_assets import prepare as prepare_frontend


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def inventory(root):
    rows = []
    for path in sorted(root.rglob('*')):
        if path.is_symlink() or path.name == '.git':
            raise ValueError(f'Symlink or Git metadata in release: {path}')
        if path.is_file():
            rows.append({'path': path.relative_to(root).as_posix(), 'sha256': digest(path), 'size': path.stat().st_size})
    return sorted(rows, key=lambda row: row["path"])


def prepare(repo, *, target_platforms=None, include_examples=True):
    from management_common.instance_seed import prepare as prepare_seed
    seed = prepare_seed(repo)
    specification = json.loads((seed / 'manifest.json').read_text(encoding='utf-8'))
    if specification['schema'] != 'tfi.instance-seed.v1':
        raise ValueError('Unsupported instance seed')
    manifest = specification['engineering']
    if target_platforms is not None:
        from management_common.distribution.targets import resolve_targets
        manifest.update(resolve_targets({'target_platforms': target_platforms}, manifest.get('features', [])))
    for name, relative in manifest['files'].items():
        if Path(relative).parts != ('data', name):
            raise ValueError('Invalid seed directory')
        (seed / relative).mkdir(parents=True, exist_ok=True)
    actual = [row for row in inventory(seed) if row['path'] != 'manifest.json']
    if actual != sorted(specification['inventory'], key=lambda row: row['path']):
        raise ValueError('Example seed differs from its recorded inventory')
    # Instance content is only area files; secrets and accounts never ship.
    if {path.name for path in (seed / 'data').iterdir()} != set(manifest['files']):
        raise ValueError('Example seed data must consist of its declared areas')
    from scripts.tfi_seed_selection import plan
    manifest, selected_sql, excluded = plan(seed, manifest, include_examples=include_examples)
    manifest['include_examples'] = include_examples
    suffix = '-' + '-'.join(target_platforms) if target_platforms else ''
    # Keep transient copies below MAX_PATH for the base Windows installation.
    build = repo / ('.build/w' if target_platforms == ['windows'] else '.build/example_instance' + suffix)
    if build.is_symlink() or (repo / '.build').is_symlink():
        raise ValueError('Build directory cannot be a symlink')
    build.mkdir(parents=True, exist_ok=True)
    destination = build / 'engineering'
    temporary = build / 'engineering.pending'
    if temporary.exists():
        shutil.rmtree(temporary)
    temporary.mkdir()
    # Source installs run Web from this checkout. Inventory the same built
    # browser assets in the bundle that the installer will find here.
    prepare_frontend(repo / 'code')
    shutil.copytree(repo / 'code', temporary / 'code',
                    ignore=shutil.ignore_patterns(*GENERATED_CODE_DIRECTORIES, '*.pyc', '*.pyo'))
    def ignore_cases(directory, names):
        base = Path(directory).relative_to(seed)
        return [name for name in names if any(
            (base / name).as_posix() == path or (base / name).as_posix().startswith(path + '/')
            for path in excluded)]
    for name in ('data', 'database'):
        shutil.copytree(seed / name, temporary / name, ignore=ignore_cases)
    if selected_sql is not None:
        (temporary / manifest['database']['path']).write_text(selected_sql, encoding='utf-8', newline='\n')
    shutil.copyfile(repo / 'INSTALL.md', temporary / 'INSTALL.md')
    rows = inventory(temporary)
    code_rows = [{**row, 'path': row['path'][5:]} for row in rows if row['path'].startswith('code/')]
    canonical = json.dumps(code_rows, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    manifest.update(schema='tfi.release-engineering.v1', inventory=rows,
                    code={'path': 'code', 'sha256': hashlib.sha256(canonical.encode()).hexdigest()},
                    installer={'entrypoint': 'code/scripts/tfi_release_install.py'})
    manifest_path = temporary / 'manifest.json'
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    # Use the installer's own read-only contract before publishing a candidate.
    # This does not prepare dependencies, create services, or import a database.
    from scripts.tfi_release_install import validate_engineering
    validate_engineering(manifest_path)
    if destination.exists():
        shutil.rmtree(destination)
    temporary.rename(destination)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--platform', choices=('linux', 'windows', 'macos'), action='append')
    parser.add_argument('--without-examples', action='store_true', help='Exclude the optional Lenia project and its owned resources')
    args = parser.parse_args()
    bundle = prepare(Path(__file__).resolve().parent, target_platforms=args.platform,
                     include_examples=not args.without_examples)
    print(f'Example seed verified; installation bundle: {bundle}')
    print('Read INSTALL.md. Instance data is never imported by this command.')


if __name__ == '__main__':
    main()
