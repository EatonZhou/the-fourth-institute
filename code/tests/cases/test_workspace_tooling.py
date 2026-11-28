import os
from pathlib import Path
import pytest
from management_common import workspace_tooling as tooling


def test_installations_are_workspace_local_and_caches_untouched(tmp_path):
    env = tooling.environment(tmp_path, path='/usr/bin')
    for name in ('UV_PYTHON_INSTALL_DIR', 'UV_PYTHON_BIN_DIR', 'UV_TOOL_DIR', 'UV_TOOL_BIN_DIR',
                 'PYTHONUSERBASE', 'NPM_CONFIG_PREFIX', 'CARGO_INSTALL_ROOT', 'PIPX_HOME', 'PIPX_BIN_DIR'):
        assert Path(env[name]).is_relative_to(tmp_path)
    assert env['UV_PYTHON_PREFERENCE'] == 'only-managed'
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
