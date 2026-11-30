"""Common source, seed and native payload assembly for desktop installers."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from prepare_install import inventory
from management_common.code_environment import GENERATED_CODE_DIRECTORIES, source_inventory
from management_common.native_download import download
from management_common.frontend_assets import prepare
from scripts.tfi_release_native_dependencies import artifact_name, unpack, package_root
from scripts.tfi_seed_selection import plan


def stage_sources(repo, destination, extra_documents=()):
    seed = public_seed(repo)
    prepare(repo / "code")
    source_inventory(repo / "code")
    shutil.copytree(repo / "code", destination / "code",
                    ignore=shutil.ignore_patterns(*GENERATED_CODE_DIRECTORIES, "*.pyc", "*.pyo"))
    for name in ("prepare_install.py", "INSTALL.md", "README.md", "README_CN.md", *extra_documents):
        shutil.copyfile(repo / name, destination / name)
    shutil.copytree(repo / "code/scripts/windows/branding", destination / "branding")
    for included, name in ((True, "example-seed.zip"), (False, "base-seed.zip")):
        bundle_seed(seed, destination / name, include_examples=included)


def public_seed(repo):
    from management_common.instance_seed import prepare as prepare_seed
    seed = prepare_seed(repo)
    specification = json.loads((seed / "manifest.json").read_text(encoding="utf-8"))
    rows = [row for row in inventory(seed) if row["path"] != "manifest.json"]
    if rows != sorted(specification["inventory"], key=lambda row: row["path"]):
        raise ValueError("Public seed differs from its inventory")
    # Instance content ships only as area files; secrets and accounts never do.
    if {path.name for path in (seed / "data").iterdir()} != set(specification["engineering"]["files"]):
        raise ValueError("Public seed data must consist of its declared areas")
    return seed


def bundle_seed(seed, archive, *, include_examples):
    """Filter before packaging: the desktop never extracts unselected files."""
    specification = json.loads((seed / 'manifest.json').read_text(encoding='utf-8'))
    manifest, sql, excluded = plan(seed, specification['engineering'], include_examples=include_examples)
    manifest['include_examples'] = include_examples
    rows = [row for row in specification['inventory'] if not any(
        row['path'] == p or row['path'].startswith(p + '/') for p in excluded)]
    if sql is not None:
        sql = sql.encode('utf-8')
        rows = [{**row, 'size': len(sql), 'sha256': hashlib.sha256(sql).hexdigest()}
                if row['path'] == manifest['database']['path'] else row for row in rows]
    specification.update(engineering=manifest, inventory=rows)
    with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as zipped:
        for row in rows:
            if sql is not None and row['path'] == manifest['database']['path']:
                zipped.writestr(row['path'], sql)
            else:
                zipped.write(seed / row['path'], row['path'])
        zipped.writestr('manifest.json', json.dumps(specification, ensure_ascii=False, indent=2) + '\n')


def bundle_engineering(engineering, archive):
    """Ship the already verified candidate, avoiding on-device assembly."""
    manifest = json.loads((engineering / 'manifest.json').read_text(encoding='utf-8'))
    with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as zipped:
        for row in manifest['inventory']:
            zipped.write(engineering / row['path'], row['path'])
        zipped.write(engineering / 'manifest.json', 'manifest.json')


def verify_prepared_payload(platform, *, target_platform="windows"):
    """Exercise packaged code and seed through the real prepare/validate path."""
    with tempfile.TemporaryDirectory(prefix="verify-" + target_platform + "-", dir=platform.parent) as temporary:
        root = Path(temporary)
        shutil.copytree(platform / "code", root / "code")
        for name in ("prepare_install.py", "INSTALL.md"):
            shutil.copyfile(platform / name, root / name)
        env = os.environ.copy()
        env.update(PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
        for options in ([], ['--without-examples']):
            seed = root / 'instance/example_instance/seed'
            if seed.exists():
                shutil.rmtree(seed)
            with zipfile.ZipFile(platform / ('base-seed.zip' if options else 'example-seed.zip')) as zipped:
                zipped.extractall(seed)
            subprocess.run([sys.executable, str(root / "prepare_install.py"), "--platform", target_platform, *options],
                           cwd=root, env=env, check=True)
            build_dir = '.build/w' if target_platform == 'windows' else '.build/example_instance-' + target_platform
            bundle_engineering(root / build_dir / 'engineering',
                               platform / ('base-engineering.zip' if options else 'example-engineering.zip'))


def bundle_native_dependencies(repo, destination, native_cache, *, target="windows/x86_64"):
    """Ship the same pinned archives consumed by the normal installer."""
    bundled = []
    packages = json.loads((repo / "code/config/release-native-dependencies.json").read_text(encoding="utf-8"))
    archives = destination / "dependencies/native/archives"
    archives.mkdir(parents=True)
    for name, package in sorted(packages["packages"][target].items()):
        entry = dict(package, name=name, platform=target)
        filename = artifact_name(entry)
        cached = download(entry, native_cache / filename)
        with tempfile.TemporaryDirectory(prefix="verify-native-", dir=native_cache) as tmp:
            tree = Path(tmp) / "contents"
            unpack(cached, tree, zipped=entry["url"].endswith(".zip"))
            package_root(tree, entry)
        shutil.copyfile(cached, archives / filename)
        bundled.append({**entry, "path": "dependencies/native/archives/" + filename,
                        "size": cached.stat().st_size})
    return bundled
