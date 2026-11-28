"""Resident tool installation locations and Workspace-local managed Python."""
from __future__ import annotations
import os
import re
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
from management_common.file_lock import lock_stream


ENTRIES = Path(__file__).resolve().parents[1] / 'scripts' / 'resident-tools'


def environment(workspace: Path, *, path: str | None = None) -> dict[str, str]:
    workspace = workspace.resolve()
    local = workspace / '.local'
    bin_dir = local / 'bin'
    return {
        'UV_PYTHON_INSTALL_DIR': str(workspace / '.python'),
        'UV_PYTHON_BIN_DIR': str(bin_dir),
        # Native uv commands may reuse an installed system interpreter when
        # this Workspace has not prepared a managed Python yet.
        'UV_PYTHON_PREFERENCE': 'managed',
        'UV_TOOL_DIR': str(local / 'uv-tools'),
        'UV_TOOL_BIN_DIR': str(bin_dir),
        'PYTHONUSERBASE': str(local),
        'NPM_CONFIG_PREFIX': str(local),
        'CARGO_INSTALL_ROOT': str(local),
        'PIPX_HOME': str(local / 'pipx'),
        'PIPX_BIN_DIR': str(bin_dir),
        'PIPX_MAN_DIR': str(local / 'share' / 'man'),
        'PORTAL_TOOLING_PYTHON': sys.executable,
        'PATH': os.pathsep.join(filter(None, (str(ENTRIES), str(bin_dir),
                                               path if path is not None else os.environ.get('PATH', '')))),
    }


def workspace_for(cwd: Path, environ: dict) -> Path:
    roots = [Path(value).resolve() for key, value in environ.items()
             if (key.startswith('PORTAL_WORKSPACE_') or key in
                 ('PORTAL_RESIDENT_WORKSPACE', 'PORTAL_LINEAGE_WORKSPACE', 'PORTAL_PROJECT_WORKSPACE'))
             and Path(value).is_absolute()]
    matches = [root for root in roots if cwd.is_relative_to(root)]
    return max(matches, key=lambda path: len(path.parts)) if matches else cwd


def _link_tree(source: Path, destination: Path) -> None:
    """Publish complete immutable versions atomically. Hard-link failure is fatal."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_symlink() or (destination.exists() and not destination.is_dir()):
        raise ValueError(f'Redirected Python installation: {destination}')
    if destination.exists():
        return
    with tempfile.TemporaryDirectory(prefix='.python-link-', dir=destination.parent) as temporary:
        staging = Path(temporary) / source.name
        shutil.copytree(source, staging, copy_function=os.link, symlinks=True)
        for directory, dirs, files in os.walk(staging):
            for name in dirs + files:
                entry = Path(directory) / name
                if entry.is_symlink() and (os.path.isabs(os.readlink(entry)) or not entry.resolve().is_relative_to(staging)):
                    raise ValueError(f'Interpreter contains an external link: {entry}')
        staging.rename(destination)


_VALUE_OPTIONS = {'-p', '--python', '--directory', '--project', '--config-file', '--cache-dir',
                  '--color', '--python-downloads-json-url', '--allow-insecure-host', '--prompt',
                  '--install-dir', '-i', '--mirror', '--pypy-mirror'}


def _options(arguments):
    options = {}
    words = []
    values = iter(arguments)
    for arg in values:
        if arg == '--':
            break
        if arg.startswith('-'):
            name, equal, value = arg.partition('=')
            if name.startswith('-p') and not name.startswith('--') and len(name) > 2:
                name, equal, value = '-p', '=', name[2:]
            options[name] = value if equal else next(values, None) if name in _VALUE_OPTIONS else True
        else:
            words.append(arg)
    return options, words


def _project_request(project, workspace):
    requirement = None
    project_root = project
    for parent in (project, *project.parents):
        pin = parent / '.python-version'
        if pin.is_file():
            versions = pin.read_text(encoding='utf-8').split()
            if versions:
                return versions[0], project_root
        config = parent / 'pyproject.toml'
        if config.is_file():
            data = tomllib.loads(config.read_text(encoding='utf-8'))
            if project_root == project:
                requirement = data.get('project', {}).get('requires-python')
                project_root = parent
            if 'workspace' in data.get('tool', {}).get('uv', {}):
                project_root = parent
        if parent == workspace:
            break
    return requirement, project_root


def _mark_read_only(version):
    if os.name == 'nt':
        return  # NTFS requires special handling to remove a read-only hard link.
    marker = version / '.portal-readonly-v2'
    if marker.is_file():
        return
    for directory, _, files in os.walk(version, followlinks=False):
        for name in files:
            path = Path(directory) / name
            mode = path.lstat().st_mode
            if name != 'EXTERNALLY-MANAGED' and stat.S_ISREG(mode) and mode & 0o222:
                path.chmod(mode & ~0o222)
    marker.touch()


def _install_shared(uv, shared, local, env, requests, options, project):
    shared.mkdir(parents=True, exist_ok=True)
    if shared.resolve() != shared:
        raise ValueError(f'Redirected instance Python repository: {shared}')
    if shared.stat().st_dev != local.parent.stat().st_dev:
        raise ValueError(f'Workspace and instance Python are on different filesystems: {local.parent}; {shared}')
    if local.resolve() != local:
        raise ValueError(f'Redirected Workspace Python directory: {local}')
    shared_env = {**env, 'UV_PYTHON_INSTALL_DIR': str(shared)}
    install = [uv, 'python', 'install', '--no-bin']
    if os.name == 'nt':
        install.append('--no-registry')
    for option in ('--offline', '--no-config', '--no-progress', '--system-certs'):
        if option in options:
            install.append(option)
    for option in ('--config-file', '--mirror', '--pypy-mirror', '--python-downloads-json-url'):
        if options.get(option):
            install.extend([option, options[option]])
    installed = []
    with (shared / '.portal.lock').open('a+b') as stream, lock_stream(stream):
        for request in requests or [None]:
            command = [uv, 'python', 'find', '--system', '--no-python-downloads', '--resolve-links']
            if request:
                command.append(request)
            result = subprocess.run(command, text=True, capture_output=True, cwd=project, env=shared_env)
            if result.returncode:
                subprocess.run([*install, *([request] if request else [])], cwd=project, env=shared_env, check=True)
                result = subprocess.run(command, text=True, stdout=subprocess.PIPE, cwd=project, env=shared_env, check=True)
            interpreter = Path(result.stdout.strip())
            if not interpreter.is_relative_to(shared):
                raise ValueError(f'Expected a shared managed interpreter: {interpreter}')
            version = shared / interpreter.relative_to(shared).parts[0]
            # uv rewrites this installation marker on explicit `uv python install`.
            # Restore owner write permission for versions prepared by earlier Portal builds.
            for flag in version.glob('lib/python*/EXTERNALLY-MANAGED'):
                if flag.is_file() and not flag.is_symlink():
                    mode = flag.stat().st_mode
                    if not mode & stat.S_IWUSR:
                        flag.chmod(mode | stat.S_IWUSR)
            _mark_read_only(version)
            _link_tree(version, local / version.name)
            path = local / interpreter.relative_to(shared)
            if not os.path.samefile(interpreter, path):
                raise ValueError(f'Workspace interpreter is not linked to the shared version: {version.name}')
            installed.append((version.name, path))
    return installed


def run_uv(arguments: list[str]) -> int:
    from management_common.instance_manifest import load
    from management_common.workspace_venv_relocation import reconcile_environment
    options, words = _options(arguments)
    cwd = Path.cwd().resolve()
    directory = (cwd / (options.get('--directory') or os.environ.get('UV_WORKING_DIR') or '.')).resolve()
    project = (directory / (options.get('--project') or os.environ.get('UV_PROJECT') or '.')).resolve()
    workspace = workspace_for(project, os.environ)
    native_path = os.pathsep.join(part for part in os.get_exec_path() if part and Path(part).resolve() != ENTRIES)
    uv = shutil.which('uv.exe' if os.name == 'nt' else 'uv', path=native_path)
    if not uv:
        raise RuntimeError('Native uv is not installed')
    # The Portal installer owns immutable, Workspace-local toolchains. Keep
    # its stricter selection policy local to this wrapper, not every shell.
    env = {**os.environ, **environment(workspace, path=native_path),
           'UV_PYTHON_PREFERENCE': 'only-managed'}
    env.pop('UV_MANAGED_PYTHON', None)
    env.pop('UV_NO_MANAGED_PYTHON', None)
    command = words[:1]
    explicit_install = words[:2] == ['python', 'install']
    prepares_environment = explicit_install or command in (['venv'], ['sync'], ['run'], ['lock']) or words[:2] in (['tool', 'install'], ['tool', 'run'])
    if not prepares_environment or any(flag in options for flag in ('--help', '-h', '--version', '-V')):
        return subprocess.call([uv, *arguments], env=env)
    if workspace == project and os.environ.get('PORTAL_RESIDENT_WORKSPACE'):
        owned = Path(os.environ['PORTAL_RESIDENT_WORKSPACE']).resolve()
        if not project.is_relative_to(owned) and not any(
            project.is_relative_to(Path(value).resolve()) for name, value in os.environ.items()
            if name.startswith('PORTAL_WORKSPACE_') and Path(value).is_absolute()
        ):
            raise ValueError(f'Choose a Workspace bound to this Resident: {project}')
    if any(flag in options for flag in ('--no-managed-python', '--system', '--install-dir', '-i')):
        raise ValueError('Resident uv requires a Workspace-managed Python installation')
    if explicit_install and any(flag in options for flag in ('--reinstall', '-r', '--upgrade', '-U')):
        raise ValueError('Install the desired Python version explicitly. Shared versions are immutable.')

    local = workspace / '.python'
    shared = load().area('features') / 'toolchains' / 'python'
    required, project_root = _project_request(project, workspace)
    request = options.get('--python') or options.get('-p') or env.get('UV_PYTHON') or required
    requests = words[2:] if explicit_install and len(words) > 2 else ([request] if request else [])
    managed_requests = []
    for item in requests:
        if '/' in item or '\\' in item:
            if explicit_install or not (directory / item).resolve().is_relative_to(local):
                raise ValueError('Python path must point into this Workspace .python directory')
        else:
            managed_requests.append(item)
    if managed_requests or not requests:
        installed = _install_shared(uv, shared, local, env, managed_requests, options, project)
    if explicit_install:
        if '--no-bin' not in options:
            _publish_python_commands(Path(env['UV_PYTHON_BIN_DIR']), workspace, installed,
                                     default='--default' in options, force='--force' in options or '-f' in options)
        return 0

    env['UV_PYTHON_DOWNLOADS'] = 'never'
    if command in (['venv'], ['sync'], ['run']):
        env.pop('VIRTUAL_ENV', None)
        env.pop('CONDA_PREFIX', None)
    effective = list(arguments)
    if command == ['venv']:
        env['UV_VENV_RELOCATABLE'] = 'true'
    result = subprocess.call([uv, *effective], env=env)
    if result == 0:
        if command == ['venv']:
            venv = (directory / (words[1] if len(words) > 1 else '.venv')).resolve()
            reconcile_environment(venv, source=workspace, target=workspace)
        elif command in (['sync'], ['run']):
            venv = (project_root / env.get('UV_PROJECT_ENVIRONMENT', '.venv')).resolve()
            reconcile_environment(venv, source=workspace, target=workspace)
    return result


def _publish_python_commands(bin_dir, workspace, installed, *, default, force):
    """Expose uv's installed Python without running the installer over linked files."""
    if not bin_dir.resolve().is_relative_to(workspace):
        raise ValueError(f'Redirected Workspace command directory: {bin_dir}')
    bin_dir.mkdir(parents=True, exist_ok=True)
    marker = b'@rem Portal Workspace Python entry\r\n'
    for version, interpreter in installed:
        match = re.match(r'([a-z]+)-(\d+)\.(\d+)\.', version)
        if match is None:
            raise ValueError(f'Unrecognized managed Python version: {version}')
        implementation, major, minor = match.groups()
        executable = 'python' if implementation == 'cpython' else implementation
        suffix = 't' if 'freethreaded' in version or interpreter.stem.endswith('t') else ''
        names = [f'{executable}{major}.{minor}{suffix}']
        if default:
            names.extend((executable + major + suffix, executable + suffix))
        relative = os.path.relpath(interpreter, bin_dir)
        for name in names:
            entry = bin_dir / (name + ('.cmd' if os.name == 'nt' else ''))
            owned = (entry.is_symlink() and entry.resolve().is_relative_to(workspace / '.python'))
            if os.name == 'nt' and entry.is_file() and not entry.is_symlink():
                with entry.open('rb') as stream:
                    owned = stream.read(len(marker)) == marker
            if os.path.lexists(entry) and not owned and not force:
                raise FileExistsError(f'Workspace command already exists: {entry}')
            with tempfile.TemporaryDirectory(prefix='.portal-link-', dir=bin_dir) as stage:
                link = Path(stage) / entry.name
                if os.name == 'nt':
                    link.write_bytes(marker + os.fsencode(f'@"%~dp0{relative.replace("%", "%%")}" %*\r\n'))
                else:
                    link.symlink_to(relative)
                link.replace(entry)
