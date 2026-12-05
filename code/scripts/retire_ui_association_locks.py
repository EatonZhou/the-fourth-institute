"""Retire UI association lock files after all file-lock writers have been stopped."""
import argparse
from contextlib import ExitStack
import json
import os
import re
import stat

from management_common.instance.manifest import instance_runtime_root


def migrate(runtime, *, apply=False):
    import fcntl

    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    result = {"apply": apply, "directory": "runtime/locks/ui-association", "eligible": 0, "removed": 0}
    with ExitStack() as stack:
        def descriptor(path, flags, parent=None):
            fd = os.open(path, flags, dir_fd=parent)
            stack.callback(os.close, fd)
            return fd

        root = descriptor(runtime, flags)
        try:
            locks = descriptor("locks", flags, root)
            directory = descriptor("ui-association", flags, locks)
        except FileNotFoundError:
            return result
        owner = os.fstat(directory)
        entries = {}
        for name in sorted(os.listdir(directory)):
            if not re.fullmatch(r"[0-9a-f]{64}\.lock", name):
                raise ValueError(f"Unexpected entry in UI lock directory: {name!r}")
            entry = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if not (stat.S_ISREG(entry.st_mode) and entry.st_nlink == 1 and entry.st_size == 0
                    and entry.st_uid == owner.st_uid and entry.st_dev == owner.st_dev):
                raise ValueError(f"Unrecognized UI lock file: {name!r}")
            fd = descriptor(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, directory)
            if not os.path.samestat(entry, os.fstat(fd)):
                raise RuntimeError("UI lock file changed during inspection")
            # Keep every inode locked until the complete batch has been checked.
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            entries[name] = entry
        result["eligible"] = len(entries)
        if apply:
            for name, entry in entries.items():
                if not os.path.samestat(entry, os.stat(name, dir_fd=directory, follow_symlinks=False)):
                    raise RuntimeError("UI lock file changed before retirement")
                os.unlink(name, dir_fd=directory)
                result["removed"] += 1
            if os.listdir(directory) or not os.path.samestat(
                    owner, os.stat("ui-association", dir_fd=locks, follow_symlinks=False)):
                raise RuntimeError("UI lock directory changed before retirement")
            os.rmdir("ui-association", dir_fd=locks)
            os.fsync(locks)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    print(json.dumps(migrate(instance_runtime_root(), apply=args.apply)))


if __name__ == "__main__":
    main()
