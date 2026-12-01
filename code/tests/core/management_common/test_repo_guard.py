"""A paired Portal repository enforces the worktree and local branch limits.

:module: operations.deployment
:design: decision_08bb2d9141f9
:profiles: local.fixture
"""
import io
import os
import shlex
import stat
import subprocess
import sys
import tarfile
from types import SimpleNamespace

import pytest

from scripts import repo_guard


def git(root, *args, ok=True):
    result = subprocess.run(["git", "-C", root, *args], capture_output=True)
    if ok:
        assert result.returncode == 0, result.stderr.decode()
    return result


@pytest.fixture
def pair(tmp_path, monkeypatch):
    # No inherited hooks, identity, or remote configuration.
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    main, dev = tmp_path / "release", tmp_path / "dev"
    main.mkdir()
    git(main, "init", "-qb", "main")
    git(main, "config", "user.name", "Fixture")
    git(main, "config", "user.email", "fixture@invalid")
    (main / "one").write_text("one")
    git(main, "add", "one")
    git(main, "commit", "-qm", "one")
    git(main, "worktree", "add", "-qb", "dev", str(dev))
    yield main, dev
    directory = main / ".git/worktrees"
    directory.chmod(stat.S_IMODE(directory.stat().st_mode) | stat.S_IWUSR)


def test_local_refs_and_normal_git_workflows(pair, tmp_path):
    main, dev = pair
    git(main, "branch", "legacy")
    assert repo_guard.ensure_pair(main, dev)["worktrees_readonly"]
    for root in (main, dev):
        for args in (("branch", "topic"), ("checkout", "-b", "topic"), ("switch", "-c", "topic")):
            result = git(root, *args, ok=False)
            assert result.returncode and "只有 dev 和 main 两个分支" in result.stderr.decode()
            assert git(root, "branch", "--list", "topic").stdout == b""
    (dev / "two").write_text("two")
    git(dev, "add", "two")
    git(dev, "commit", "-qm", "two")
    git(main, "merge", "--ff-only", "dev")
    git(main, "branch", "-f", "legacy", "main")
    git(main, "branch", "-d", "legacy")
    other = tmp_path / "remote.git"
    git(main, "init", "--bare", "-b", "main", str(other))
    git(main, "remote", "add", "origin", str(other))
    git(main, "push", "-u", "origin", "main")
    peer = tmp_path / "peer"
    git(main, "clone", str(other), str(peer))
    git(peer, "branch", "topic")
    git(peer, "-c", "user.name=Peer", "-c", "user.email=peer@invalid", "commit", "--allow-empty", "-m", "peer")
    git(peer, "push")
    git(main, "pull", "--ff-only")
    git(dev, "merge", "--ff-only", "main")
    assert git(dev, "rev-parse", "HEAD").stdout == git(peer, "rev-parse", "HEAD").stdout
    with tarfile.open(fileobj=io.BytesIO(git(main, "archive", "main").stdout)) as archive:
        assert archive.extractfile("two").read() == b"two"


def test_old_worktree_cleanup_and_idempotent_repair(pair, tmp_path):
    main, dev = pair
    legacy = tmp_path / "old detached"
    git(main, "worktree", "add", "--detach", str(legacy))
    hooks = main / ".git/hooks"
    hook = hooks / "reference-transaction"
    log = tmp_path / "transactions"
    original = '#!/bin/sh\necho "$1" >> "$RECEIPT"\ntee -a "$RECEIPT" | grep -q refs/tags/veto && exit 1\nexit 0\n'
    # Use a path local to this fixture for both worktrees.
    hook.write_text(original.replace('"$RECEIPT"', shlex.quote(str(log))))
    hook.chmod(0o755)
    result = repo_guard.ensure_pair(main, dev)
    assert not result["worktrees_readonly"]
    first = hook.stat()
    assert repo_guard.ensure_pair(main, dev) == result
    assert hook.stat().st_ino == first.st_ino
    assert git(legacy, "branch", "topic", ok=False).returncode
    git(dev, "tag", "allowed")
    assert git(dev, "tag", "veto", ok=False).returncode
    assert "prepared" in log.read_text() and "committed" in log.read_text()
    assert " refs/tags/allowed" in log.read_text()
    git(main, "worktree", "remove", str(legacy))
    assert repo_guard.ensure_pair(main, dev)["worktrees_readonly"]
    hook.unlink()
    directory = main / ".git/worktrees"
    directory.chmod(directory.stat().st_mode | stat.S_IWUSR)
    assert repo_guard.ensure_pair(main, dev, repair=False)["status"] == "repair_needed"
    assert not hook.exists() and directory.stat().st_mode & stat.S_IWUSR
    assert repo_guard.ensure_pair(main, dev)["worktrees_readonly"]
    assert repo_guard.ensure_pair(main, dev, repair=False)["status"] == "installed"
    assert git(dev, "tag", "veto-again", ok=False).returncode
    assert git(main, "branch", "repaired", ok=False).returncode
    assert directory.stat().st_mode & 0o222 == 0
    if not os.access(directory, os.W_OK):
        assert git(main, "worktree", "add", "--detach", str(tmp_path / "denied"), ok=False).returncode


def test_scope_and_cleanup_forwarding(pair, tmp_path, monkeypatch):
    main, dev = pair
    assert repo_guard.ensure_instance(SimpleNamespace(development_enabled=False))["status"] == "release_only"
    assert repo_guard.ensure_pair(tmp_path / "archive", tmp_path / "archive-dev")["status"] == "no_git"
    unrelated = tmp_path / "unrelated"
    git(main, "init", "-qb", "dev", str(unrelated))
    with pytest.raises(ValueError, match="same repository"):
        repo_guard.ensure_pair(main, unrelated)
    assert not (main / ".git/hooks/reference-transaction").exists()
    import scripts
    cleanup = SimpleNamespace(main=lambda argv: argv)
    monkeypatch.setitem(sys.modules, "scripts.repo_guard_cleanup", cleanup)
    monkeypatch.setattr(scripts, "repo_guard_cleanup", cleanup, raising=False)
    for argv in (["report"], ["cleanup", "--path", "a b", "--owner-approved"]):
        assert repo_guard.main(argv) == argv
