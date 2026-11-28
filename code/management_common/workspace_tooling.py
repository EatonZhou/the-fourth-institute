"""Resident tool installation locations and Workspace-local managed Python."""
from __future__ import annotations
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib
from management_common.file_lock import lock_stream


def environment(workspace: Path, *, path: str | None = None) -> dict[str, str]:
    workspace = workspace.resolve()
    bin_dir = workspace / '.local' / 'bin'
    return {
        'UV_PYTHON_INSTALL_DIR': str(workspace / '.python'),
        'UV_PYTHON_BIN_DIR': str(bin_dir), 'UV_PYTHON_PREFERENCE': 'only-managed',
        'UV_TOOL_DIR': str(workspace / '.local' / 'uv-tools'), 'UV_TOOL_BIN_DIR': str(bin_dir),
        'PYTHONUSERBASE': str(workspace / '.local'),
        'NPM_CONFIG_PREFIX': str(workspace / '.local'),
        'CARGO_INSTALL_ROOT': str(workspace / '.local'),
        'PIPX_HOME': str(workspace / '.local' / 'pipx'), 'PIPX_BIN_DIR': str(bin_dir),
        'PATH': os.pathsep.join([str(Path(__file__).resolve().parents[1] / 'scripts' / 'resident-tools'),
                                str(bin_dir), path if path is not None else os.environ.get('PATH', '')]),
    }


def workspace_for(cwd: Path, environ: dict) -> Path:
    roots = [Path(v).resolve() for k, v in environ.items()
             if k.startswith('PORTAL_') and (k.startswith('PORTAL_WORKSPACE_') or k.endswith('_WORKSPACE'))]
    matches = [root for root in roots if cwd.is_relative_to(root)]
    return max(matches, key=lambda p: len(p.parts)) if matches else cwd


def _link_tree(source: Path, destination: Path) -> None:
    """Publish complete immutable versions atomically; EXDEV is an explicit error."""
    import tempfile
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        return
    with tempfile.TemporaryDirectory(prefix='.python-link-', dir=destination.parent) as temporary:
        staging = Path(temporary) / source.name
        shutil.copytree(source, staging, copy_function=os.link, symlinks=True)
        # Upstream distributions contain only internal relative symlinks.
        for directory, dirs, files in os.walk(staging):
            for name in dirs + files:
                entry = Path(directory) / name
                if entry.is_symlink() and (os.path.isabs(os.readlink(entry)) or not entry.resolve().is_relative_to(staging)):
                    raise ValueError(f'Interpreter contains an external link: {entry}')
        staging.rename(destination)


def run_uv(arguments: list[str], *, workspace: Path | None = None) -> int:
    from management_common.instance_manifest import load
    cwd = Path.cwd().resolve()
    # Honor uv's directory/project selection before choosing the owning Workspace.
    project = cwd
    for index, arg in enumerate(arguments):
        if arg in ('--directory', '--project') and index + 1 < len(arguments):
            project = (cwd / arguments[index + 1]).resolve()
        elif arg.startswith(('--directory=', '--project=')):
            project = (cwd / arg.split('=', 1)[1]).resolve()
    workspace = workspace.resolve() if workspace else workspace_for(project, os.environ)
    shim = Path(__file__).resolve().parents[1] / 'scripts' / 'resident-tools'
    native_path = os.pathsep.join(p for p in os.environ.get('PATH', '').split(os.pathsep) if Path(p).resolve() != shim)
    uv = shutil.which('uv', path=native_path)
    if not uv:
        raise RuntimeError('Native uv is not installed')
    env = {**os.environ, **environment(workspace, path=native_path)}
    shared = load().area('features') / 'toolchains' / 'python'
    shared.mkdir(parents=True, exist_ok=True)
    local = workspace / '.python'
    local.mkdir(parents=True, exist_ok=True)
    request = None
    for index, arg in enumerate(arguments):
        if arg in ('-p', '--python') and index + 1 < len(arguments):
            request = arguments[index + 1]
        elif arg.startswith('--python='):
            request = arg.split('=', 1)[1]
    if request is None:
        for parent in (project, *project.parents):
            pin = parent / '.python-version'
            config = parent / 'pyproject.toml'
            if pin.is_file():
                request = pin.read_text().strip().splitlines()[0]
                break
            if config.is_file():
                request = tomllib.loads(config.read_text()).get('project', {}).get('requires-python')
                if request:
                    break
            if parent == workspace:
                break
    # Path requests must already be within the Workspace; never capture system Python.
    if request and ('/' in request or '\\' in request):
        if not (project / request).resolve().is_relative_to(local):
            raise ValueError('Python path must point into this Workspace .python directory')
        request = None
    with (shared / '.portal.lock').open('a+b') as stream, lock_stream(stream):
        shared_env = {**env, 'UV_PYTHON_INSTALL_DIR': str(shared)}
        subprocess.run([uv, 'python', 'install', '--no-bin', *([request] if request else [])],
                       env=shared_env, check=True)
        for version in shared.iterdir():
            if version.is_dir() and not version.is_symlink() and not version.name.startswith('.'):
                _link_tree(version, local / version.name)
    # Disable downloads here: every interpreter must have passed through the shared store.
    result = subprocess.run([uv, *arguments], env={**env, 'UV_PYTHON_DOWNLOADS': 'never'})
    # uv emits absolute interpreter links. Make the tool's internal links relocatable.
    for directory, dirs, files in os.walk(workspace):
        dirs[:] = [name for name in dirs if name not in ('.git', '.python', 'HDD', 'node_modules')]
        if 'pyvenv.cfg' not in files:
            continue
        for entry in (Path(directory) / 'bin').glob('*'):
            if entry.is_symlink() and os.path.isabs(os.readlink(entry)) and entry.resolve().is_relative_to(workspace):
                target = os.path.relpath(entry.resolve(), entry.parent)
                entry.unlink()
                entry.symlink_to(target)
    return result.returncode
