"""Source-directory moves in a disposable Git repository.

:module: operations.deployment
:design: decision_08bb2d9141f9
"""
import json
import subprocess

import pytest

from scripts import move_source_directory as moves


def git(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args], text=True).strip()


@pytest.fixture
def trees(tmp_path, monkeypatch):
    main = tmp_path / 'release'
    main.mkdir()
    git(main, 'init', '-q', '-b', 'main')
    (main / '.gitignore').write_text('node_modules\n__pycache__/\n.pytest_cache/\nprivate.*\n')
    old = main / 'old'
    old.mkdir()
    (old / 'written file.py').write_text('published')
    git(main, 'add', '.')
    git(main, '-c', 'user.name=Test', '-c', 'user.email=test@example.org', 'commit', '-qm', 'initial')
    dev = tmp_path / 'dev'
    git(main, 'worktree', 'add', '-qb', 'dev', str(dev))
    monkeypatch.setattr(moves.tfi_dev, 'configuration', lambda: {'dev': str(dev), 'main': str(main)})
    return dev, main


def test_move_and_verify_across_publication(trees, capsys):
    dev, main = trees
    old = dev / 'old'
    new = dev / 'new area' / 'component'
    code = old / 'written file.py'
    code.write_text('staged')
    git(dev, 'add', '--', 'old/written file.py')
    code.write_text('work in progress')
    deps = old / 'nested/node_modules'
    deps.mkdir(parents=True)
    (deps / 'library.js').write_text('installed')
    cache = old / '__pycache__'
    cache.mkdir()
    (cache / 'written.cpython-312.pyc').write_bytes(b'compiled')
    (old / 'unused/empty').mkdir(parents=True)
    assert moves.main(['move', 'old', 'new area/component']) == 0
    assert json.loads(capsys.readouterr().out)['old_path_exists'] == {'dev': False, 'release': True}
    assert git(dev, 'show', ':new area/component/written file.py') == 'staged'
    assert (new / code.name).read_text() == 'work in progress'
    assert (new / 'nested/node_modules/library.js').read_text() == 'installed'
    assert not (new / cache.name).exists()
    assert not (new / 'unused').exists()
    assert (main / 'old' / code.name).read_text() == 'published'
    assert moves.main(['verify', 'old']) == 1
    git(dev, '-c', 'user.name=Test', '-c', 'user.email=test@example.org', 'commit', '-qm', 'move')
    git(main, 'merge', '--ff-only', 'dev')
    assert moves.main(['verify', 'old']) == 0


@pytest.mark.parametrize('filename', ['notes.md', 'private.env', 'private.pyc', '__pycache__/personal.txt',
                                      '.pytest_cache/v/cache/personal'])
def test_unknown_files_stop_before_any_move(trees, filename):
    dev, _ = trees
    old = dev / 'old'
    file = old / filename
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(b'keep me')
    with pytest.raises(ValueError, match='Untracked'):
        moves.main(['move', 'old', 'new'])
    assert file.read_bytes() == b'keep me'
    assert (old / 'written file.py').is_file()
    assert not (dev / 'new').exists()
    assert git(dev, 'diff', '--cached', '--name-only') == ''


@pytest.mark.parametrize('interruption', ['before_index_commit', 'after_index_commit'])
def test_resume_interrupted_rename(trees, monkeypatch, interruption):
    dev, main = trees
    old = dev / 'old'
    deps = old / 'node_modules'
    deps.mkdir()
    (deps / 'installed').touch()
    original_git = moves.tfi_dev.git

    def interrupt(root, *args):
        if args[:2] == ('mv', '--'):
            if interruption == 'before_index_commit':
                old.rename(dev / 'new')
            else:
                original_git(root, *args)
            raise InterruptedError('interrupted')
        return original_git(root, *args)

    with monkeypatch.context() as local:
        local.setattr(moves.tfi_dev, 'git', interrupt)
        with pytest.raises(InterruptedError):
            moves.main(['move', 'old', 'new'])
    assert moves.main(['move', 'old', 'new']) == 0
    assert (dev / 'new/node_modules/installed').is_file()
    assert git(dev, 'ls-files', 'old', 'new') == 'new/written file.py'
    assert (main / 'old/written file.py').is_file()


def test_refuses_redirected_destination_and_collision(trees):
    dev, main = trees
    (dev / 'outside').symlink_to(main, target_is_directory=True)
    with pytest.raises(ValueError, match='Redirected'):
        moves.main(['move', 'old', 'outside/injected'])
    (dev / 'new').mkdir()
    with pytest.raises(ValueError, match='unused'):
        moves.main(['move', 'old', 'new'])
    assert not (main / 'injected').exists()
    assert git(dev, 'ls-files', 'old') == 'old/written file.py'
