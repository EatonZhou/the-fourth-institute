import os
from pathlib import Path
import pytest
from management_common import workspace_tooling as tooling


def test_installations_are_workspace_local_and_caches_untouched(tmp_path):
    env = tooling.environment(tmp_path, path='/usr/bin')
    for name in ('UV_PYTHON_INSTALL_DIR', 'UV_PYTHON_BIN_DIR', 'UV_TOOL_DIR', 'UV_TOOL_BIN_DIR',
                 'PYTHONUSERBASE', 'NPM_CONFIG_PREFIX', 'CARGO_INSTALL_ROOT', 'PIPX_HOME', 'PIPX_BIN_DIR'):
        assert Path(env[name]).is_relative_to(tmp_path)
    assert env['UV_PYTHON_PREFERENCE'] == 'managed'
    assert not any('CACHE' in key or key == 'HOME' for key in env)


def test_link_tree_preserves_data_and_internal_links(tmp_path):
    source = tmp_path / 'shared' / 'cpython-test'
    source.mkdir(parents=True)
    (source / 'python').write_bytes(b'interpreter')
    (source / 'python3').symlink_to('python')
    dest = tmp_path / 'workspace' / '.python' / source.name
    tooling._link_tree(source, dest)
    assert (dest / 'python').stat().st_ino == (source / 'python').stat().st_ino
    assert (dest / 'python').stat().st_nlink == 2
    assert os.readlink(dest / 'python3') == 'python'
    tooling._link_tree(source, dest)
    assert (dest / 'python').read_bytes() == b'interpreter'


def test_interpreter_external_link_rejected(tmp_path):
    source = tmp_path / 'shared'
    source.mkdir()
    (source / 'bad').symlink_to('/usr/bin/python3')
    with pytest.raises(ValueError, match='external link'):
        tooling._link_tree(source, tmp_path / '.python' / 'version')
    assert not (tmp_path / '.python' / 'version').exists()


def test_current_bound_workspace_selected_over_resident_home(tmp_path):
    own, other = tmp_path / 'own', tmp_path / 'project'
    env = {'PORTAL_RESIDENT_WORKSPACE': str(own), 'PORTAL_WORKSPACE_AAAAAAAAAAAA': str(other)}
    assert tooling.workspace_for(other / 'subdir', env) == other


def test_codex_thread_uses_portal_workspace_tool_environment(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from management_portal.execution.codex_backend import CodexBackend
    workspace = str(tmp_path / 'workspace')
    monkeypatch.setattr(CodexBackend, '_execution_context_path', lambda *_args, **_kwargs: tmp_path / 'context')
    request = SimpleNamespace(runtime_options={'config_overrides': {'shell_environment_policy.set': {
        'PORTAL_RESIDENT_WORKSPACE': workspace}}}, metadata={}, permission_profile='read')
    env = CodexBackend._runtime_thread_config(request)['shell_environment_policy.set']
    assert env['UV_PYTHON_INSTALL_DIR'] == str(Path(workspace) / '.python')
    assert Path(env['PATH'].split(os.pathsep)[0]) == tooling.ENTRIES


def test_uv_help_uses_native_tool_without_creating_an_installation(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(tooling.shutil, 'which', lambda *_args, **_kwargs: '/test/uv')
    calls = []
    monkeypatch.setattr(tooling.subprocess, 'call', lambda argv, **_kwargs: calls.append(argv) or 0)
    assert tooling.run_uv(['--version']) == 0
    assert calls == [['/test/uv', '--version']]
    assert not (tmp_path / '.python').exists()
    assert not (tmp_path / '.local').exists()


def test_native_uv_can_use_system_python_in_empty_workspace(tmp_path):
    import shutil
    import subprocess
    import sys
    uv = shutil.which('uv', path=os.pathsep.join(
        part for part in os.get_exec_path() if Path(part).resolve() != tooling.ENTRIES))
    if not uv:
        pytest.skip('Native uv is not installed')
    env = {**os.environ, **tooling.environment(tmp_path, path=str(Path(sys.executable).parent))}
    for key in ('UV_PYTHON', 'UV_MANAGED_PYTHON', 'UV_NO_MANAGED_PYTHON', 'VIRTUAL_ENV'):
        env.pop(key, None)
    result = subprocess.run([uv, 'run', '--offline', '--no-project', '--no-config',
                             '--no-python-downloads', 'python', '-c', 'print("available")'],
                            cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'available'
    assert not (tmp_path / '.python').exists()


def test_portal_uv_wrapper_keeps_managed_installation_policy(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(tooling.shutil, 'which', lambda *_args, **_kwargs: '/test/uv')
    environments = []
    monkeypatch.setattr(tooling.subprocess, 'call',
                        lambda argv, **kwargs: environments.append(kwargs['env']) or 0)
    assert tooling.run_uv(['--version']) == 0
    assert environments[0]['UV_PYTHON_PREFERENCE'] == 'only-managed'


@pytest.mark.skipif(os.name == 'nt', reason='POSIX file mode fixture')
def test_uv_mutable_install_marker_is_not_frozen(tmp_path):
    marker = tmp_path / 'EXTERNALLY-MANAGED'
    marker.write_bytes(b'managed')
    binary = tmp_path / 'python'
    binary.write_bytes(b'fixture')
    tooling._mark_read_only(tmp_path)
    assert marker.stat().st_mode & 0o200
    assert not binary.stat().st_mode & 0o222


@pytest.mark.skipif(os.name == 'nt', reason='POSIX link fixture')
def test_python_command_entry_does_not_change_the_interpreter(tmp_path):
    py = tmp_path / '.python' / 'cpython-3.13.13-linux-x86_64-gnu' / 'bin' / 'python3.13'
    py.parent.mkdir(parents=True)
    py.write_bytes(b'interpreter')
    py.chmod(0o555)
    bin_dir = tmp_path / '.local' / 'bin'
    versions = [('cpython-3.13.13-linux-x86_64-gnu', py)]
    tooling._publish_python_commands(bin_dir, tmp_path, versions, default=True, force=False)
    tooling._publish_python_commands(bin_dir, tmp_path, versions, default=True, force=False)
    for name in ('python', 'python3', 'python3.13'):
        assert not (bin_dir / name).readlink().is_absolute()
        assert (bin_dir / name).samefile(py)
    assert py.stat().st_mode & 0o777 == 0o555
