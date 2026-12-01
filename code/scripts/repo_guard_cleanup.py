"""Inventory and retire individual linked checkouts of the configured Portal pair."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess

from management_common.file.lock import lock_stream
from scripts.tfi_dev import configuration, lock


def git(root, *args):
    return subprocess.check_output(["git", "--no-optional-locks", "-C", root, *args])


def records(raw):
    return [os.fsdecode(field) for field in raw.split(b"\0") if field]


def worktrees(root):
    entries = {}
    for block in git(root, "worktree", "list", "--porcelain", "-z").split(b"\0\0"):
        fields = {k: v for line in records(block) for k, _, v in [line.partition(" ")]}
        if fields:
            entries[Path(fields["worktree"])] = fields
    return entries


def dev_files(root):
    entries = {}
    for row in records(git(root, "ls-tree", "-rz", "--full-tree", "refs/heads/dev")):
        metadata, name = row.split("\t", 1)
        mode, _, oid = metadata.split()
        entries[name] = [mode, oid]
    return entries


def working_blob(root, name, algorithm):
    """Compare raw bytes, including symlink targets and the Git executable bit."""
    path = root / name
    if any(parent.is_symlink() for parent in path.parents if root in parent.parents):
        return None
    try:
        info = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    h = hashlib.new(algorithm)
    if stat.S_ISLNK(info.st_mode):
        target = os.fsencode(os.readlink(path))
        h.update(b"blob %d\0" % len(target) + target)
        mode = "120000"
    elif stat.S_ISREG(info.st_mode):
        h.update(b"blob %d\0" % info.st_size)
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                h.update(chunk)
        mode = "100755" if info.st_mode & stat.S_IXUSR else "100644"
    else:
        raise ValueError(f"Inspect nested repository, directory or special file before removal: {path}")
    return [mode, h.hexdigest()]


def changes(path, baseline, algorithm):
    staged = set(records(git(path, "diff", "--cached", "--name-only", "--no-renames", "-z", "HEAD")))
    dirty = set(records(git(path, "diff", "--name-only", "--no-renames", "-z")))
    # Include ignored files: even an otherwise clean tree can contain uncommitted work.
    other = set(records(git(path, "ls-files", "--others", "-z")))
    index = {}
    for row in records(git(path, "ls-files", "-v", "--stage", "-z")):
        meta, name = row.split("\t", 1)
        tag, mode, oid, stage = meta.split()
        if stage != "0" or tag != "H" or mode == "160000":
            raise ValueError(f"Inspect exceptional index entry before removal: {path / name}")
        if name in staged:
            index[name] = [mode, oid]
    result = []
    for name in sorted(staged | dirty | other):
        reference = baseline.get(name)
        item = {"path": name, "dev": reference, "working": working_blob(path, name, algorithm)}
        if name in staged:
            item["index"] = index.get(name)
        result.append(item)
    return result


def registry_directory(root):
    return Path(os.fsdecode(git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")).rstrip("\n")) / "worktrees"


def missing_index(root, path, head):
    for entry in registry_directory(root).iterdir():
        pointer = (entry / "gitdir").read_bytes().rstrip(b"\n")
        if (entry / os.fsdecode(pointer)).resolve() == path / ".git":
            args = ["git", "--git-dir", entry, "--work-tree", root, "diff", "--cached",
                    "--binary", "--no-ext-diff", "--no-textconv", head, "--"]
            patch = subprocess.check_output(args)
            return hashlib.sha256(patch).hexdigest() if patch else None
    raise ValueError(f"Missing registration metadata: {path}")


def inspect(root, path, fields, baseline, algorithm):
    head = fields["HEAD"]
    ancestor = subprocess.run(["git", "-C", root, "merge-base", "--is-ancestor", head, "dev"]).returncode
    if ancestor not in (0, 1):
        raise ValueError(f"Cannot resolve checkout history: {path}")
    items = []
    if "locked" in fields or path.is_symlink():
        raise ValueError(f"Checkout locked or redirected: {path}")
    index_diff = None
    if "prunable" in fields and not os.path.lexists(path):
        index_diff = missing_index(root, path, head)
        kind = "owner_changes" if index_diff else "missing"
    else:
        if Path(os.fsdecode(git(path, "rev-parse", "--show-toplevel")).rstrip("\n")) != path:
            raise ValueError(f"Not the registered checkout: {path}")
        if git(path, "rev-parse", "--path-format=absolute", "--git-common-dir") != git(root, "rev-parse", "--path-format=absolute", "--git-common-dir"):
            raise ValueError(f"Checkout now belongs to another repository: {path}")
        items = changes(path, baseline, algorithm)
        kind = "owner_changes" if any(item["working"] != item["dev"] or item.get("index", item["dev"]) != item["dev"] for item in items) else "redundant"
    if ancestor == 1:
        kind = "unmerged"
    row = {"path": str(path), "head": head, "branch": fields.get("branch"), "class": kind, "changes": items}
    if index_diff:
        row["missing_index_sha256"] = index_diff
    row["fingerprint"] = hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()
    return row


def extra_entries(dev, release):
    trees = worktrees(dev)
    if trees.get(dev, {}).get("branch") != "refs/heads/dev" or trees.get(release, {}).get("branch") != "refs/heads/main":
        raise ValueError("Expected configured Dev and Release checkouts")
    return {p: e for p, e in trees.items() if p not in (dev, release)}


def report(dev, release):
    entries = extra_entries(dev, release)
    baseline = dev_files(dev)
    algorithm = git(dev, "rev-parse", "--show-object-format").decode().strip()
    rows = []
    for path, fields in entries.items():
        try:
            rows.append(inspect(dev, path, fields, baseline, algorithm))
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            rows.append({"path": str(path), "class": "inspect", "error": str(exc)})
    return rows


def remove(dev, release, path, fingerprint, owner_approved=False):
    directory = registry_directory(dev)
    guard_lock = directory.parent / "portal-repo-guard.lock"
    with lock(dev), guard_lock.open("a+b") as stream, lock_stream(stream):
        entries = extra_entries(dev, release)
        if path not in entries:
            raise ValueError("Only a registered extra worktree can be removed")
        if any(path in other.parents for other in (*entries, dev, release)):
            raise ValueError("Another registered checkout is nested in this directory")
        algorithm = git(dev, "rev-parse", "--show-object-format").decode().strip()
        tree = inspect(dev, path, entries[path], dev_files(dev), algorithm)
        if tree["fingerprint"] != fingerprint:
            raise ValueError("Checkout changed since the report")
        if tree["class"] not in {"missing", "redundant"} and not owner_approved:
            raise ValueError("The checkout owner must decide how to retain or publish its changes")
        mode = stat.S_IMODE(directory.stat().st_mode)
        try:
            directory.chmod(mode | stat.S_IWUSR)
            git(dev, "worktree", "remove", "--force", str(path))
        finally:
            directory.chmod(mode if extra_entries(dev, release) else mode & ~0o222)
        if path in worktrees(dev) or os.path.lexists(path):
            raise ValueError(f"Removal incomplete: {path}")
        return {"removed": str(path), "fingerprint": fingerprint}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="action", required=True)
    subs.add_parser("report")
    cleanup = subs.add_parser("cleanup")
    cleanup.add_argument("--path", required=True, type=Path)
    cleanup.add_argument("--fingerprint", required=True)
    cleanup.add_argument("--owner-approved", action="store_true", help="The owner has decided the fate of unique content.")
    args = parser.parse_args(argv)
    cfg = configuration()
    dev, release = Path(cfg["dev"]), Path(cfg["main"])
    if args.action == "report":
        result = report(dev, release)
    else:
        result = remove(dev, release, args.path.absolute(), args.fingerprint, args.owner_approved)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
