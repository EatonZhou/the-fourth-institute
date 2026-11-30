"""Prepare the pinned native programs selected by a code checkout's catalog.

They are installed beside the code in dependencies/native, shared by every
instance running that code. No package manager, elevation, global PATH change or
service activation. PostgreSQL is located from here when an instance is created;
the manifest then records it because its version is bound to the database.
"""
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import tarfile
import tempfile
import zipfile

from management_common.code_environment import dependencies_directory, native_directory
from management_common.distribution.targets import identify_host
from management_common.file.lock import lock_stream
from management_common.installation_progress import report
from management_common.native_output import run_native_capture
from management_common.native_download import (
    DISPLAY_NAMES, download,
)

PACKAGES = ('postgres', 'nats', 'node')
WINDOWS_PACKAGES = (*PACKAGES, 'git')
MAX_EXPANDED = 2 * 1024 * 1024 * 1024


def packages_for_host(host=None):
    return WINDOWS_PACKAGES if (host or identify_host())['platform'] == 'windows' else PACKAGES


def artifact_name(entry):
    digest = entry['sha256']
    if not re.fullmatch(r'[0-9a-f]{64}', digest):
        raise ValueError('Invalid native dependency digest')
    return digest + '.archive'


def catalog_entry(code, name, *, host=None):
    """The pinned artifact of one native program for this host and checkout."""
    if name not in WINDOWS_PACKAGES:
        raise ValueError('Unknown native dependency: ' + str(name))
    host = host or identify_host()
    platform_key = host['platform'] + '/' + host['architecture']
    catalog = json.loads((Path(code) / 'config/release-native-dependencies.json').read_text(encoding='utf-8'))['packages']
    if platform_key not in catalog:
        raise ValueError('No native dependency artifacts for ' + platform_key)
    if host['platform'] == 'linux':
        import platform
        libc, _ = platform.libc_ver()
        if libc and libc != 'glibc':
            raise ValueError('Pinned native programs require glibc Linux')
    directory = native_directory(code, name, host)
    if directory.resolve() != directory.absolute():
        raise ValueError('Native dependency directory is redirected')
    return dict(catalog[platform_key][name], name=name, platform=platform_key, directory=str(directory))


def postgres_dependency(directory):
    """The manifest's data-bound PostgreSQL location, from a prepared program directory."""
    directory = Path(directory)
    suffix = '.exe' if os.name == 'nt' else ''
    for program in ('initdb', 'postgres', 'pg_isready', 'psql', 'createdb'):
        if not (directory / 'bin' / (program + suffix)).is_file():
            raise ValueError('PostgreSQL directory lacks ' + program)
    if not (directory / 'share/postgres.bki').is_file():
        raise ValueError('PostgreSQL directory lacks its initialization files')
    return {key: str(directory / key) for key in ('bin', 'lib', 'share')}


def unpack(archive, destination, *, zipped=False):
    if os.name == 'nt':
        # Python's elevated mkdtemp parent can grant only Administrators. PG's
        # restricted-token child disables that group, so its DLLs need a grant
        # to the actual user SID. This new extraction root supplies that ACL.
        from management_common.file.permissions import ensure_private_directory
        ensure_private_directory(destination)
    else:
        destination.mkdir()
    if zipped:
        with zipfile.ZipFile(archive) as source:
            members = source.infolist()
            if sum(row.file_size for row in members) > MAX_EXPANDED or len(members) > 30000:
                raise ValueError('Native dependency archive exceeds expansion limit')
            for row in members:
                path = PurePosixPath(row.filename)
                if (path.is_absolute() or '..' in path.parts or '\\' in row.filename
                        or ':' in row.filename or stat.S_ISLNK(row.external_attr >> 16)):
                    raise ValueError('Unsafe native dependency archive member')
            source.extractall(destination)
    else:
        with tarfile.open(archive) as source:
            members = source.getmembers()
            if sum(row.size for row in members) > MAX_EXPANDED or len(members) > 30000:
                raise ValueError('Native dependency archive exceeds expansion limit')
            # Python 3.12 data filter rejects devices, path traversal and links
            # leaving the destination; internal Node npm links remain usable.
            source.extractall(destination, members=members, filter='data')


def package_root(tree, entry):
    suffix = '.exe' if entry['platform'].startswith('windows/') else ''
    expected = ('bin/postgres' + suffix if entry['name'] == 'postgres' else
                'nats-server' + suffix if entry['name'] == 'nats' else
                'cmd/git.exe' if entry['name'] == 'git' else
                'node.exe' if suffix else 'bin/node')
    candidates = [tree, *[p for p in tree.iterdir() if p.is_dir()]]
    matches = [p for p in candidates if (p / expected).is_file()]
    if len(matches) != 1:
        raise ValueError('Native dependency archive has no unique expected layout')
    return matches[0]


def verify(entry):
    root = Path(entry['directory'])
    suffix = '.exe' if entry['platform'].startswith('windows/') else ''
    if entry['name'] == 'postgres':
        commands = {'postgres': [str(root / 'bin' / ('postgres' + suffix)), '--version']}
    elif entry['name'] == 'nats':
        commands = {'nats': [str(root / ('nats-server' + suffix)), '--version']}
    elif entry['name'] == 'git':
        commands = {'git': [str(root / 'cmd/git.exe'), '--version']}
    else:
        node = root / 'node.exe' if suffix else root / 'bin/node'
        npm = root / 'node_modules/npm/bin/npm-cli.js' if suffix else root / 'lib/node_modules/npm/bin/npm-cli.js'
        commands = {'node': [str(node), '--version'], 'npm': [str(node), str(npm), '--version']}
    environment = native_environment(entry)
    versions = {}
    for name, command in commands.items():
        result = run_native_capture(command, env=environment, timeout=90)
        version = result.stdout.strip()
        if result.returncode or not version:
            status = f'0x{result.returncode & 0xffffffff:08X}'
            detail = ' (required DLL missing)' if status == '0xC0000135' else ''
            raise RuntimeError(f'Native dependency cannot run on this host: {name}; exit {status}{detail}')
        expected_version = entry.get('reported_version', entry['version'])
        if name != 'npm' and not re.search(r'(?<![\d.])' + re.escape(expected_version) + r'(?![\d.])', version):
            raise ValueError('Native dependency version differs from its catalog: ' + name)
        versions[name] = version
    return versions


def native_environment(entry):
    """PostgreSQL's private libraries stay with its own executables."""
    environment = {key: value for key, value in os.environ.items()
                   if key in {'PATH', 'SystemRoot', 'SYSTEMROOT', 'WINDIR', 'LANG', 'TMP', 'TEMP', 'TMPDIR'}
                   or key.startswith('LC_')}
    if entry['name'] == 'postgres':
        library = str(Path(entry['directory']) / 'lib')
        if os.name == 'nt':
            environment['PATH'] = library + os.pathsep + environment.get('PATH', '')
        else:
            environment['DYLD_LIBRARY_PATH' if entry['platform'].startswith('macos/') else 'LD_LIBRARY_PATH'] = library
    return environment


def prepare(code, names=None, *, offline=False):
    """Download, unpack and probe pinned programs; reuse verified ones."""
    base = dependencies_directory(code) / 'native'
    base.mkdir(parents=True, exist_ok=True)
    if base.resolve() != base.absolute():
        raise ValueError('Code dependencies cannot be redirected')
    with (base / '.prepare.lock').open('a+b') as stream, lock_stream(stream):
        return [_prepare(base, catalog_entry(code, name), offline=offline)
                for name in (packages_for_host() if names is None else names)]


def _prepare(base, entry, *, offline):
    destination = Path(entry['directory'])
    receipt = destination / 'tfi-native-dependency.json'
    if destination.is_symlink():
        raise ValueError('Native dependency directory is redirected')
    if destination.exists():
        if not receipt.is_file() or json.loads(receipt.read_text(encoding='utf-8'))['artifact'] != entry:
            raise ValueError('Refusing to replace unowned or mismatched native programs')
    else:
        with tempfile.TemporaryDirectory(prefix='.prepare-', dir=base) as temporary:
            archive = download(entry, base / 'archives' / artifact_name(entry), offline=offline)
            report('正在解压并校验 ' + DISPLAY_NAMES.get(entry['name'], entry['name']))
            tree = Path(temporary) / 'contents'
            unpack(archive, tree, zipped=entry['url'].endswith('.zip'))
            source = package_root(tree, entry)
            (source / receipt.name).write_text(json.dumps({'artifact': entry}, indent=2) + '\n', encoding='utf-8')
            source.rename(destination)
    compatibility = {}
    if entry['name'] == 'postgres' and entry['platform'].startswith('windows/'):
        from scripts.windows.utf8_manifest import prepare_postgres
        from scripts.windows.msvc_runtime import prepare as prepare_crt
        compatibility = prepare_postgres(destination)
        compatibility['msvc_runtime'] = prepare_crt(
            base, Path(entry['directory']) / 'bin', entry['platform'].split('/')[1], offline=offline)
    # Probe before any service registration. A failed probe leaves its
    # receipt for diagnosis/retry and never activates an incomplete program.
    value = {'artifact': entry, 'resolved_versions': verify(entry), 'status': 'verified'}
    if compatibility:
        value['windows_compatibility'] = compatibility
    receipt.write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')
    return value


if __name__ == '__main__':
    import argparse
    import sys
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--code', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--package', action='append', choices=WINDOWS_PACKAGES)
    parser.add_argument('--offline', action='store_true')
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    print(json.dumps(prepare(args.code.resolve(), args.package, offline=args.offline), ensure_ascii=False))
