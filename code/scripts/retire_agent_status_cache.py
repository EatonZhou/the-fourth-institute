"""Preview disposable Home projections. Apply only after all old Web writers exit."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import management_portal  # noqa: F401 - assemble feature task kinds before queuing cleanup
from management_common.directory.paths import cleanup_location
from management_common.directory.retention import RetentionStore, automatic_cache_owner
from management_common.file.lock import try_lock_descriptor
from management_common.portal.database import portal_database
from management_common.portal.paths import path as portal_path


def _group(name):
    if name == "status_cache.json":
        return "status"
    if re.fullmatch(r"status_cache\.usage/[a-f0-9]{64}\.json", name):
        return "usage"
    raise ValueError(f"Unexpected cache name: {name}")


def _validate(path, group):
    data = json.loads(path.read_bytes())
    if group == "status":
        if isinstance(data, dict) and all(k.startswith(("disk_status:", "agent_status_summary:")) for k in data):
            return
    elif isinstance(data, dict) and data.get("format") == "usage-dictionary-v1":
        match = re.fullmatch(r"token_usage:v\d+:(.*)", data.get("key", ""))
        if match and sha256(("token_usage:" + match[1]).encode()).hexdigest() == path.stem:
            return
    raise ValueError(f"Unrecognized cache contents: {path.name}")


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _inventory(root, locks):
    files = {}
    folders = [root, root / "status_cache.usage"]
    for folder in folders:
        if folder.is_symlink():
            raise ValueError(f"Unsafe cache folder: {folder}")
        if not folder.exists():
            continue
        for path in folder.iterdir():
            if path == folders[1]:
                continue
            if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
                raise ValueError(f"Unsafe cache entry: {path}")
            name = path.relative_to(root).as_posix()
            group = _group(name.removesuffix(".lock"))
            files[path] = path.stat()
            if name.endswith(".lock"):
                if files[path].st_size:
                    raise ValueError(f"Unexpected nonempty lock: {path}")
                if locks is not None:
                    handle = locks.enter_context(path.open("r+b"))
                    if not try_lock_descriptor(handle.fileno()):
                        raise RuntimeError("Old Web writer still active")
            else:
                _validate(path, group)
    return files


def _registrations(db, connection, root):
    prefix = cleanup_location(root) + "/"
    rows = connection.execute(
        f'''SELECT location,category,cache_group,owner_id FROM "{db.schema}".artifacts
            WHERE starts_with(location,%s) OR location=%s''', (prefix, prefix[:-1]),
    ).fetchall()
    targets = []
    for row in rows:
        location = row["location"]
        name = location[len(prefix):]
        if (row["category"] != "cache" or row["cache_group"] != _group(name)
                or row["owner_id"] != automatic_cache_owner(location)):
            raise ValueError(f"Foreign retention declaration: {location}")
        targets.append(root / name)
    return targets


def retire(*, apply=False):
    root = portal_path("cache") / "agent_status"
    db = portal_database(schema="directory_lifecycle")
    with ExitStack() as locks:
        files = _inventory(root, locks if apply else None)
        with db.readonly_snapshot() as conn:
            targets = _registrations(db, conn, root)
        report = dict(files=len(files), bytes=sum(s.st_size for s in files.values()),
                      registrations=len(targets), apply=apply)
        if not apply:
            return report

        store = RetentionStore()
        jobs = []
        with store.database.transaction() as conn:
            store.queue.lock(conn)
            current = _registrations(store.database, conn, root)
            if set(current) != set(targets):
                raise RuntimeError("Cache registrations changed, preview again")
            for path, before in files.items():
                if _identity(path.lstat()) != _identity(before):
                    raise RuntimeError(f"Cache changed: {path}")
            # Enqueue only the enumerated files. Older snapshots may predate
            # retention registration. Never recursively delete their parent.
            if targets:
                store.unregister_tree(targets, connection=conn)
            for path, before in files.items():
                owner = automatic_cache_owner(cleanup_location(path))
                jobs.append(store.queue.enqueue(
                    path, owner_id=owner, actor="retire-agent-status-cache", connection=conn,
                    operation_id=f"retire:{owner}:{before.st_dev}:{before.st_ino}:{before.st_mtime_ns}",
                ))
    for job in jobs:
        store.queue.advance(job)
    for folder in (root / "status_cache.usage", root):
        if folder.exists():
            folder.rmdir()  # Fail closed if a writer or unrelated file remains.
    with db.readonly_snapshot() as conn:
        if _registrations(db, conn, root):
            raise RuntimeError("Cache registrations remain")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Remove only validated legacy caches and locks")
    print(json.dumps(retire(apply=parser.parse_args().apply)))
