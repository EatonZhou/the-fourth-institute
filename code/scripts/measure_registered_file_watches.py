"""Count expected registered-content watches for a given set of open repositories."""
import argparse
from collections import Counter
import json

from pathlib import Path

from management_portal.resources.registry_store import get_registry_store
from management_portal.resources.resource_identity_backend import repo_checkout_paths
from management_portal.notifications.content_files import SourceWatcher, git_directories, ignored


def measure(open_ids):
    sources, git, recursive = {}, {}, set()
    excluded, existing = Counter(), Counter()
    tables = get_registry_store().readonly_snapshots("repo", "article")
    for kind, (_, rows) in tables.items():
        for rid, record in rows.items():
            paths = repo_checkout_paths(record) if kind == "repo" else [
                root["path"] for root in record.get("roots", ()) if root.get("path")
            ]
            for raw in set(paths):
                root = Path(raw).resolve()
                if not root.is_dir():
                    continue
                existing[kind] += 1
                if ignored(root):
                    excluded[kind] += 1
                    continue
                sources.setdefault(root, set()).add(rid)
                if kind == "article" or rid in open_ids:
                    recursive.add(root)
    for root, ids in sources.items():
        for directory in git_directories(root):
            git.setdefault(directory, set()).update(ids)
    watcher = SourceWatcher(sources, git, recursive, None, None, None)
    demand = {path for root in sources.keys() | git.keys() for path, _ in watcher._directories(root, root)}
    return {"existing_locations": dict(existing), "excluded_locations": dict(excluded),
            "recursive_roots": len(recursive), "watch_demand": len(demand), "watch_limit": watcher.limit}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--open-repo", action="append", default=[])
    print(json.dumps(measure(set(parser.parse_args().open_repo))))
