"""Repository publication ownership follows the live process across worktrees.

:module: operations.deployment
"""
from pathlib import Path
import subprocess
import sys

import pytest

from scripts.tfi_dev import lock


@pytest.fixture
def worktrees(tmp_path):
    main, dev = tmp_path / "main", tmp_path / "dev"
    subprocess.run(["git", "init", "-b", "main", str(main)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(main), "-c", "user.name=Publication test",
                    "-c", "user.email=publication@example.invalid", "commit", "--allow-empty",
                    "-m", "Initial tree"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(main), "worktree", "add", "-b", "dev", str(dev)],
                   check=True, capture_output=True)
    return main, dev


@pytest.mark.parametrize("crash", [False, True])
def test_publication_lock_rejects_live_owner_and_recovers_after_exit(worktrees, crash):
    main, dev = worktrees
    source = Path(__file__).resolve().parents[2]
    child = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from scripts.tfi_dev import lock
with lock(Path(sys.argv[2])):
    print('held', flush=True)
    sys.stdin.readline()
"""
    process = subprocess.Popen([sys.executable, "-B", "-c", child, str(source), str(main)],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True)
    try:
        assert process.stdout.readline() == "held\n"
        inode = (main / ".git/tfi-development.lock").stat().st_ino
        with pytest.raises(BlockingIOError, match="Another publisher"):
            with lock(dev):
                pytest.fail("a second worktree acquired the live publisher's lock")
        if crash:
            process.kill()
        else:
            process.stdin.write("finish\n")
            process.stdin.flush()
        _, stderr = process.communicate(timeout=10)
        assert not stderr
        assert process.returncode != 0 if crash else process.returncode == 0
        with lock(dev):
            assert (main / ".git/tfi-development.lock").stat().st_ino == inode
            with pytest.raises(BlockingIOError):
                with lock(main):
                    pytest.fail("recovery created a second lock inode")
        with lock(main):
            assert (main / ".git/tfi-development.lock").stat().st_ino == inode
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=10)


def test_publication_lock_releases_on_business_exception(worktrees):
    main, dev = worktrees
    failure = RuntimeError("publication failed")
    with pytest.raises(RuntimeError) as raised:
        with lock(main):
            raise failure
    assert raised.value is failure
    with lock(dev):
        pass
