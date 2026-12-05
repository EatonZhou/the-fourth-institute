"""Invalidations for editor operations and independently changed registered sources."""
from functools import wraps
import logging
import os
from pathlib import Path
import threading

from .bus import publish_projection_change
from .file_watch import RecursiveFileChangeWatcher

LOGGER = logging.getLogger(__name__)


def changed_files(mutation):
    """File owner operations take the registered ID as their first argument."""
    @wraps(mutation)
    def apply(*args, **kwargs):
        result = mutation(*args, **kwargs)
        rid = args[0] if args else kwargs.get("article_id") or kwargs["repo_id"]
        publish_files(rid)
        return result
    return apply


def publish_files(rid):
    try:
        publish_projection_change(rid.split("_", 1)[0] + "_files", rid)
    except Exception:
        LOGGER.exception("File invalidation failed for %s", rid)


def registered_sources(types):
    if "article" in types:
        from management_portal.features.article import registry as articles
        for row in articles.load_article_records():
            for item in row.get("roots", []):
                if item.get("path"):
                    yield row["id"], Path(item["path"])
    if "repo" in types:
        from management_portal.resources import resource_identity_backend as repos
        for row in repos.load_repo_records():
            for path in repos.repo_checkout_paths(row):
                yield row["id"], Path(path)


def git_directories(root):
    for parent in (root, *root.parents):
        marker = parent / ".git"
        if marker.is_dir():
            yield marker.resolve()
            return
        if marker.is_file():
            prefix, _, value = marker.read_text(errors="replace").strip().partition(": ")
            if prefix == "gitdir" and value:
                private = (parent / value).resolve()
                yield private
                shared = private / "commondir"
                if shared.is_file():
                    yield (private / shared.read_text().strip()).resolve()
            return


class SourceWatcher(RecursiveFileChangeWatcher):
    def __init__(self, sources, git, changed, overflow, refresh):
        self.sources = sources
        self.git = git
        self.refresh = refresh
        self.changed = changed
        super().__init__(set(sources) | set(git), self._change, overflow,
                         thread_name="registered-content-files")

    def _add_tree(self, root, add_watch):
        # Never descend into Git object databases, linked directories or caches.
        for ancestor in root.parents:
            if ancestor in self.git and root.relative_to(ancestor).parts[0] != "refs":
                return
        if root.name == ".git" and root not in self.git:
            self.refresh()
            return
        for directory, children, _ in os.walk(root):
            if self._stopped.is_set():
                return
            here = Path(directory)
            if here in self.git:
                children[:] = [name for name in children if name == "refs"]
            else:
                children[:] = [name for name in children if name not in {".git", "__pycache__"}]
            self._add_directory(here, add_watch)

    def _change(self, raw):
        path = Path(raw)
        if path.name == ".git" or path in self.sources:
            self.refresh()
        targets = set()
        for ancestor in (path, *path.parents):
            if ancestor in self.git:
                parts = path.relative_to(ancestor).parts
                if parts and (parts[0] not in {"HEAD", "index", "packed-refs", "refs", "FETCH_HEAD",
                                               "MERGE_HEAD", "config"} or parts[-1].endswith(".lock")):
                    return
                targets.update(self.git[ancestor])
                break
            targets.update(self.sources.get(ancestor, ()))
        for target in targets:
            self.changed(target)


class RegisteredFileEvents:
    """Resource index lifecycle owns one detector for overlapping article and repo roots."""
    def __init__(self, types, discover=registered_sources):
        self.types = types
        self.discover = discover
        self.refresh = threading.Event()
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._run, name="registered-content-roots", daemon=True)
        self.thread.start()

    def _locations(self):
        sources, git = {}, {}
        for rid, raw in self.discover(self.types):
            root = raw.resolve()
            if root.is_dir():
                sources.setdefault(root, set()).add(rid)
        for root, ids in sources.items():
            for directory in git_directories(root):
                git.setdefault(directory, set()).update(ids)
        return sources, git

    def _run(self):
        watcher = None
        rebuild = threading.Event()

        def overflow():
            # Directory-create events may have been lost. Reinstall recursively.
            rebuild.set()
            self.refresh.set()

        try:
            while not self.stopped.is_set():
                self.refresh.clear()
                try:
                    sources, git = self._locations()
                    if (watcher is None or sources != watcher.sources or git != watcher.git
                            or rebuild.is_set() or not watcher.status()["ready"]
                            or watcher.status()["last_error"]):
                        if watcher:
                            watcher.stop()
                        rebuild.clear()
                        watcher = SourceWatcher(sources, git, publish_files, overflow, self.refresh.set)
                        watcher.start()
                        # Invalidate after installation to cover edits during watch replacement.
                        while watcher._thread.is_alive() and not watcher.status()["ready"]:
                            if self.stopped.wait(.05):
                                return
                        for target in set().union(*sources.values()):
                            publish_files(target)
                except Exception:
                    LOGGER.exception("Cannot reconcile registered content file watches")
                if not self.stopped.is_set():
                    self.refresh.wait(60)
        finally:
            if watcher:
                watcher.stop()

    def stop(self):
        self.stopped.set()
        self.refresh.set()
        self.thread.join()
