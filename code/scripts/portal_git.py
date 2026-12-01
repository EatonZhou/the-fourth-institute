"""Read registered Portal worktrees and extract immutable publication inputs."""
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile


def changed_paths(repo, before, after):
    # A moved module can have consumers under either import name.
    listing = subprocess.check_output(
        ["git", "diff", "--no-relative", "--no-renames", "--name-only", "-z", before, after, "--"],
        cwd=repo,
    )
    return os.fsdecode(listing).rstrip("\0").split("\0") if listing else []


def registered_worktrees(repo):
    listing = subprocess.check_output(
        ["git", "--no-optional-locks", "-C", repo, "worktree", "list", "--porcelain", "-z"],
        stderr=subprocess.PIPE,
    )
    trees = {}
    for record in os.fsdecode(listing).split("\0\0"):
        if not record:
            continue
        fields = {}
        for field in record.rstrip("\0").split("\0"):
            key, _, value = field.partition(" ")
            fields[key] = value
        trees[Path(fields["worktree"])] = fields
    return trees


def extract_snapshot(repo, reference, destination, paths, *, regular_files_only=False):
    with tempfile.TemporaryFile(dir=destination) as archive:
        subprocess.run(["git", "archive", "--format=tar", reference, "--", *paths],
                       cwd=repo, stdout=archive, check=True)
        archive.seek(0)
        with tarfile.open(fileobj=archive) as tree:
            if regular_files_only and any(not (entry.isfile() or entry.isdir()) for entry in tree):
                raise ValueError("Seed snapshot must contain regular source files")
            tree.extractall(destination, filter="data")
