"""Retiring registered task checkouts preserves staged and unpublished work.

:module: platform.core
"""
import shutil
import subprocess

import pytest

from scripts.repo_guard_cleanup import remove, report


def git(root, *args):
    return subprocess.check_output(["git", "-C", root, *args], text=True).strip()


@pytest.fixture
def pair(tmp_path):
    release = tmp_path / "release"
    release.mkdir()
    git(release, "init", "-qb", "main")
    git(release, "config", "user.name", "Fixture")
    git(release, "config", "user.email", "fixture@example.invalid")
    (release / "source").write_text("base")
    git(release, "add", "source")
    git(release, "commit", "-qm", "base")
    dev, task = tmp_path / "dev", tmp_path / "task"
    git(release, "worktree", "add", "-qb", "dev", str(dev))
    git(release, "worktree", "add", "-q", "--detach", str(task))
    return dev, release, task


def test_staged_content_and_ignored_files_require_current_owner_decision(pair):
    dev, release, task = pair
    (task / "source").write_text("staged work")
    git(task, "add", "source")
    (task / "source").write_text("base")
    (release / ".git/info/exclude").write_text("local-notes\n")
    (task / "local-notes").write_text("unique")
    row, = report(dev, release)
    assert row["class"] == "owner_changes"
    assert {x["path"] for x in row["changes"]} == {"source", "local-notes"}
    with pytest.raises(ValueError, match="owner"):
        remove(dev, release, task, row["fingerprint"])
    (task / "local-notes").write_text("changed")
    with pytest.raises(ValueError, match="changed"):
        remove(dev, release, task, row["fingerprint"], owner_approved=True)
    assert task.is_dir()


def test_cleanup_compares_bytes_to_dev_and_restores_registry_mode(pair):
    dev, release, task = pair
    for p in (dev, task):
        (p / "source").write_text("published")
    git(dev, "commit", "-qam", "published")
    row, = report(dev, release)
    assert row["class"] == "redundant"
    directory = release / ".git/worktrees"
    mode = directory.stat().st_mode & 0o777
    try:
        directory.chmod(0o555)
        remove(dev, release, task, row["fingerprint"])
        assert directory.stat().st_mode & 0o777 == 0o555
        assert report(dev, release) == [] and not task.exists()
        with pytest.raises(ValueError, match="extra"):
            remove(dev, release, dev, row["fingerprint"])
    finally:
        directory.chmod(mode)


def test_missing_checkout_and_unmerged_checkout_are_distinguished(pair):
    dev, release, task = pair
    git(task, "commit", "--allow-empty", "-qm", "independent")
    row, = report(dev, release)
    assert row["class"] == "unmerged"
    with pytest.raises(ValueError, match="owner"):
        remove(dev, release, task, row["fingerprint"])
    git(task, "checkout", "--detach", "-q", "main")
    shutil.rmtree(task)
    row, = report(dev, release)
    assert row["class"] == "missing"
    remove(dev, release, task, row["fingerprint"])
    assert report(dev, release) == []


def test_prunable_checkout_preserves_unique_staged_blobs(pair):
    dev, release, task = pair
    (task / "notes").write_text("only in the index")
    git(task, "add", "notes")
    shutil.rmtree(task)
    row, = report(dev, release)
    assert row["class"] == "owner_changes" and row["missing_index_sha256"]
    with pytest.raises(ValueError, match="owner"):
        remove(dev, release, task, row["fingerprint"])
