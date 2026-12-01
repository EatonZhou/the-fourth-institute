#!/usr/bin/env python3
"""Install the Git guard on the selected Portal instance's paired checkouts."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from management_common.file.lock import lock_stream
from management_common.instance.manifest import load

HOOK = '''#!/usr/bin/env python3
# Portal repository guard (reference-transaction).
import os
from pathlib import Path
import subprocess
import sys

updates = sys.stdin.buffer.read()
if sys.argv[1:] == ["prepared"]:
    for line in updates.splitlines():
        old, new, ref = line.split(b" ", 2)
        if not ref.startswith(b"refs/heads/") or ref in (b"refs/heads/dev", b"refs/heads/main"):
            continue
        if not new.strip(b"0") or old.strip(b"0"):
            continue
        # Git also supplies a zero old value for an unconditional update.
        if subprocess.run(["git", "show-ref", "--verify", "--quiet", ref]).returncode:
            sys.exit("Portal: 只有 dev 和 main 两个分支")
previous = Path(__file__).with_name("reference-transaction.portal-previous")
if os.access(previous, os.X_OK):
    sys.exit(subprocess.run([previous, *sys.argv[1:]], input=updates).returncode)
'''.encode('utf-8')


def _git(root, *args):
    return subprocess.check_output(["git", "-C", root, *args])


def _git_path(root, *args):
    return Path(os.fsdecode(_git(root, "rev-parse", "--path-format=absolute", *args)).removesuffix("\n")).resolve()


def _registered(root):
    entries = {}
    for record in _git(root, "worktree", "list", "--porcelain", "-z").split(b"\0\0"):
        fields = dict(field.split(b" ", 1) for field in record.split(b"\0") if b" " in field)
        if b"worktree" in fields:
            entries[Path(os.fsdecode(fields[b"worktree"])).resolve()] = fields.get(b"branch")
    return entries


def _install_hook(directory):
    directory.mkdir(exist_ok=True, parents=True)
    hook = directory / "reference-transaction"
    if hook.is_file() and not hook.is_symlink() and hook.read_bytes() == HOOK:
        if not os.access(hook, os.X_OK):
            hook.chmod(0o755)
        return
    previous = hook.with_name("reference-transaction.portal-previous")
    # Keep the original available until the atomic swap, including relative links.
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as temp:
        candidate = Path(temp.name)
        temp.write(HOOK)
    try:
        candidate.chmod(0o755)
        if os.path.lexists(hook):
            with tempfile.TemporaryDirectory(dir=directory) as temp_dir:
                backup = Path(temp_dir) / "original"
                os.link(hook, backup, follow_symlinks=False)
                os.replace(backup, previous)
        os.replace(candidate, hook)
    finally:
        candidate.unlink(missing_ok=True)


@contextmanager
def _install_lock(common, repair):
    if repair:
        with (common / "portal-repo-guard.lock").open("a+b") as stream, lock_stream(stream):
            yield
    else:
        yield


def ensure_pair(main, dev, *, repair=True):
    """Apply only to the two registered roots obtained from the deployment config."""
    main, dev = Path(main).resolve(), Path(dev).resolve()
    if not any((tree / ".git").exists() for tree in (main, dev)):
        return {"status": "no_git"}
    # Never let git walk up from an archive nested inside a different checkout.
    for tree in (main, dev):
        if not (tree / ".git").exists():
            raise ValueError("Both configured Portal checkouts must belong to the same repository")
    common = _git_path(main, "--git-common-dir")
    if common != _git_path(dev, "--git-common-dir") or main == dev:
        raise ValueError("Configured Portal roots must belong to the same repository")
    for tree in (main, dev):
        if _git_path(tree, "--show-toplevel") != tree:
            raise ValueError(f"Configured path is not a checkout root: {tree}")
    with _install_lock(common, repair):
        trees = _registered(main)
        if trees.get(main) != b"refs/heads/main" or trees.get(dev) != b"refs/heads/dev":
            raise ValueError("Configured Portal roots must be main and dev worktrees of the same repository")
        directories = {_git_path(tree, "--git-path", "hooks") for tree in (main, dev)}
        for directory in directories:
            if not directory.is_relative_to(common):
                raise ValueError("Portal hook location is outside the repository Git directory: " + str(directory))
        worktrees = common / "worktrees"
        if worktrees.is_symlink():
            raise ValueError(f"Expected a repository-owned worktree registry: {worktrees}")
        if repair:
            for directory in directories:
                _install_hook(directory)
        if repair and len(trees) == 2:
            mode = stat.S_IMODE(worktrees.stat().st_mode)
            if mode & 0o222:
                worktrees.chmod(mode & ~0o222)
                # An add may already have registered before chmod took effect.
                trees = _registered(main)
                if len(trees) != 2:
                    worktrees.chmod(mode)
        readonly = not bool(worktrees.stat().st_mode & 0o222)
        hooks = [directory / "reference-transaction" for directory in directories]
        ready = all(not hook.is_symlink() and hook.is_file() and os.access(hook, os.X_OK)
                    and hook.read_bytes() == HOOK for hook in hooks)
        return {"status": "installed" if ready and (len(trees) > 2 or readonly) else "repair_needed",
                "hook_ready": ready, "registered_worktrees": len(trees), "worktrees_readonly": readonly}


def ensure_instance(instance, *, repair=True):
    if not instance.development_enabled:
        return {"status": "release_only"}
    roots = [instance.code_root(name) for name in ("release", "dev")]
    if any(path.name != "code" for path in roots):
        raise ValueError("Expected Portal deployment code directories")
    return ensure_pair(roots[0].parent, roots[1].parent, repair=repair)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("report", "cleanup"):
        from scripts import repo_guard_cleanup
        return repo_guard_cleanup.main(argv)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["install", "check"])
    parser.add_argument("--instance-root", type=Path)
    args = parser.parse_args(argv)
    result = ensure_instance(load(args.instance_root), repair=args.command == "install")
    print(json.dumps(result, ensure_ascii=False))
    return int(result["status"] == "repair_needed")


if __name__ == "__main__":
    raise SystemExit(main())
