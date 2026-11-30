"""
:module: platform.core
"""
import os
from pathlib import Path
import shlex
import subprocess
import sys

import pytest

from management_common.workspace_venv_relocation import reconcile_environment, reconcile_moved_workspaces

pytestmark = pytest.mark.skipif(os.name == 'nt', reason='POSIX executable and symlink fixture')


def make_environment(workspace):
    interpreter = workspace / '.python' / 'cpython-fixture' / 'bin' / 'python3'
    interpreter.parent.mkdir(parents=True)
    interpreter.write_text('#!/bin/sh\nexec ' + shlex.quote(sys.executable) + ' "$@"\n')
    interpreter.chmod(0o755)
    venv = workspace / 'task' / '.venv'
    binaries = venv / 'bin'
    binaries.mkdir(parents=True)
    (venv / 'pyvenv.cfg').write_text(f'home = {interpreter.parent}\nversion_info = 3.13\n')
    (binaries / 'python').symlink_to(interpreter)
    (binaries / 'python3').symlink_to('python')
    greeting = binaries / 'example'
    greeting.write_text(f'#!{binaries / "python3"}\nprint("entry point works")\n')
    greeting.chmod(0o750)
    return venv


def test_new_env_interpreter_becomes_relative_without_altering_external_or_arbitrary_links(tmp_path):
    workspace = tmp_path / 'workspace'
    venv = make_environment(workspace)
    (venv / 'bin' / 'unmanaged').symlink_to(sys.executable)
    (workspace / 'data-link').symlink_to('task')
    assert reconcile_environment(venv, source=workspace, target=workspace) == 1
    assert not os.path.isabs(os.readlink(venv / 'bin' / 'python'))
    assert os.readlink(venv / 'bin' / 'python3') == 'python'
    assert (venv / 'bin' / 'unmanaged').readlink() == Path(sys.executable)
    assert (workspace / 'data-link').readlink() == Path('task')


def test_moving_whole_workspace_rewrites_python_home_and_runnable_entrypoint(tmp_path):
    original = tmp_path / 'old-project'
    workspace = original / 'workspace'
    venv = make_environment(workspace)
    # Exercise a relative Python link alongside old absolute cfg and shebang.
    reconcile_environment(venv, source=workspace, target=workspace)
    moved = tmp_path / 'new project with spaces'
    original.rename(moved)
    assert reconcile_moved_workspaces(original, moved) == 2
    venv = moved / venv.relative_to(original)
    config = (venv / 'pyvenv.cfg').read_text()
    assert f'home = {moved / "workspace/.python/cpython-fixture/bin"}' in config
    entry = venv / 'bin' / 'example'
    assert entry.stat().st_mode & 0o777 == 0o750
    assert subprocess.check_output([entry], text=True).strip() == 'entry point works'
    assert reconcile_moved_workspaces(original, moved) == 0


def test_legacy_absolute_link_and_shell_entrypoint_move(tmp_path):
    source = tmp_path / 'old workspace'
    venv = make_environment(source)
    console = venv / 'bin' / 'example'
    console.write_text('#!/bin/sh\n\'\'\'exec\' ' + shlex.quote(str(venv / 'bin/python'))
                       + ' "$0" "$@"\n\' \'\'\'\nprint("entry point works")\n')
    target = tmp_path / 'new workspace'
    source.rename(target)
    assert reconcile_moved_workspaces(source, target) == 3
    result = target / venv.relative_to(source)
    assert not (result / 'bin' / 'python').readlink().is_absolute()
    assert subprocess.check_output([result / 'bin' / 'example'], text=True).strip() == 'entry point works'


def test_society_move_completion_reconciles_python_before_reporting_success(tmp_path, monkeypatch):
    from management_portal.society_service import directory_relocation
    source, target = tmp_path / 'source', tmp_path / 'target'
    make_environment(source)
    source.rename(target)
    monkeypatch.setattr(directory_relocation, 'require_idle_directory', lambda *_: None)
    def native_dependencies(old, new):
        assert (old, new) == (source, target)
        assert str(source) not in (target / 'task/.venv/pyvenv.cfg').read_text()
        assert not (target / 'task/.venv/bin/python').readlink().is_absolute()
        return {'errors': []}
    monkeypatch.setattr(directory_relocation.directory_move_owner, 'reconcile_dependencies', native_dependencies)
    assert directory_relocation._reconcile_dependencies(source, target) == {'errors': []}
