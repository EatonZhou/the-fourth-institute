"""Invalidations for editor operations and independently changed registered sources."""
from functools import wraps
import errno
import hashlib
import inspect
import logging
import os
from pathlib import Path
import threading
import time

from .bus import NatsNotificationListener, NotificationHub, get_notification_publisher, publish_projection_change
from .file_watch import RecursiveFileChangeWatcher

LOGGER = logging.getLogger(__name__)


def changed_files(mutation):
    """File owner operations take the registered ID as their first argument."""
    identity_parameter = next(iter(inspect.signature(mutation).parameters))

    @wraps(mutation)
    def apply(*args, **kwargs):
        result = mutation(*args, **kwargs)
        rid = args[0] if args else kwargs[identity_parameter]
        publish_files(rid)
        return result
    return apply


def publish_files(rid):
    try:
        publish_projection_change(rid.split("_", 1)[0] + "_files", rid)
    except Exception:
        LOGGER.exception("File invalidation failed for %s", rid)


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


# Leave capacity for the index detector, Web, systemd and other instances.
WATCH_LIMIT = 8192
SCAN_SECONDS = 60
INTEREST_SUBJECT = "portal.content.open_repos"
SKIP_NAMES = {".git", "__pycache__", ".tmp", "node_modules", ".venv", "venv",
              ".virtualenvs", "archive", "archives", ".archive", "archived", "归档"}


def ignored(root):
    return any(part.casefold() in SKIP_NAMES for part in root.parts) or any(
        (parent / "pyvenv.cfg").is_file() for parent in (root, *root.parents)
    )


def renew_open_repos(actor, repo_ids):
    """Only an authorized viewer can request recursive observation of a registered repo."""
    from management_portal import permission_system

    visible = permission_system.permitted_ids(actor, "ResolveResource", "address", repo_ids)
    if visible:
        get_notification_publisher().publish(INTEREST_SUBJECT, {"repos": sorted(visible)})


class SourceWatcher(RecursiveFileChangeWatcher):
    def __init__(self, sources, git, recursive_roots, changed, overflow, refresh, *, limit=WATCH_LIMIT):
        self.sources = sources
        self.git = git
        self.recursive_roots = recursive_roots
        self.refresh = refresh
        self.changed = changed
        self.limit = limit
        self.fallback = set()
        self.snapshots = {}
        super().__init__(set(sources) | set(git), self._change, overflow,
                         thread_name="registered-content-files")

    def _installation_priority(self, path):
        return (path not in self.recursive_roots, path not in self.sources, str(path))

    def _owner(self, path):
        return next((root for root in (path, *path.parents)
                     if root in self.git or root in self.sources), None)

    def _directories(self, path, root):
        if root in self.git:
            parts = path.relative_to(root).parts
            if parts and parts[0] != "refs":
                return
        elif path != root and (ignored(path) or not any(path.is_relative_to(r) for r in self.recursive_roots)):
            return
        for directory, children, files in os.walk(path):
            here = Path(directory)
            if self._stopped.is_set():
                return
            if root in self.git:
                if here == root:
                    children[:] = [name for name in children if name == "refs"]
                    files = [name for name in files if name in self.git_files]
            elif not any(here.is_relative_to(r) for r in self.recursive_roots):
                children.clear()
            else:
                children[:] = [name for name in children if name.casefold() not in SKIP_NAMES
                               and not (here / name).is_symlink() and not (here / name / "pyvenv.cfg").is_file()]
            children.sort()
            yield here, files

    git_files = {"HEAD", "index", "packed-refs", "FETCH_HEAD", "MERGE_HEAD", "config"}

    def _add_tree(self, path, add_watch):
        root = self._owner(path)
        if root is None or root in self.fallback:
            return
        for here, _ in self._directories(path, root):
            with self._lock:
                if here in self._watch_by_path:
                    continue
                if len(self._paths_by_watch) < self.limit:
                    try:
                        self._add_directory(here, add_watch)
                        continue
                    except OSError as exc:
                        if exc.errno == errno.ENOENT:
                            continue
                        self._set_error(exc)
                self.fallback.add(root)
                return

    def _change(self, raw):
        path = Path(raw)
        if path.name == ".git" or path in self.sources:
            self.refresh()
        targets = set()
        for ancestor in (path, *path.parents):
            if ancestor in self.git:
                parts = path.relative_to(ancestor).parts
                if parts and (parts[0] not in self.git_files | {"refs"} or parts[-1].endswith(".lock")):
                    return
                targets.update(self.git[ancestor])
                break
            targets.update(self.sources.get(ancestor, ()))
        for target in targets:
            self.changed(target)

    def scan_unwatched(self):
        with self._lock:
            roots = self.fallback.copy() if self._ready else self.sources.keys() | self.git.keys()
        for root in roots:
            digest = hashlib.blake2b()
            for here, files in self._directories(root, root):
                for entry in (here, *(here / name for name in sorted(files))):
                    try:
                        stat = entry.lstat()
                    except FileNotFoundError:
                        continue
                    digest.update(os.fsencode(entry))
                    digest.update(f"\0{stat.st_ino}:{stat.st_mtime_ns}:{stat.st_size}\0".encode())
            current = digest.digest()
            if self.snapshots.get(root) != current:
                for rid in self.git.get(root, set()) | self.sources.get(root, set()):
                    self.changed(rid)
                self.snapshots[root] = current

    def status(self):
        with self._lock:
            return {**super().status(), "watch_limit": self.limit, "at_capacity": bool(self.fallback),
                    "scan_roots": len(self.fallback) if self._ready else len(self.sources.keys() | self.git.keys())}


class RegisteredFileEvents:
    """One detector across overlapping roots, with bounded inotify and scan fallback."""
    def __init__(self, types, discover):
        self.types = types
        self.discover = discover
        self.refresh = threading.Event()
        self.stopped = threading.Event()
        self.lock = threading.Lock()
        self.leases = {}
        self.watcher = None
        self.listener = None
        if "repo" in types:
            hub = NotificationHub(32)
            hub.subscribe(self._interest)
            self.listener = NatsNotificationListener(hub, component="content-watch", subject=INTEREST_SUBJECT)
            self.listener.start()
        self.thread = threading.Thread(target=self._run, name="registered-content-roots", daemon=True)
        self.thread.start()

    def _interest(self, event):
        if event.subject != INTEREST_SUBJECT:
            return
        now = time.monotonic()
        with self.lock:
            for rid in event.payload.get("repos", []):
                if self.leases.get(rid, 0) <= now:
                    self.refresh.set()
                self.leases[rid] = now + 90

    def _locations(self):
        sources, git, recursive = {}, {}, set()
        with self.lock:
            now = time.monotonic()
            self.leases = {rid: until for rid, until in self.leases.items() if until > now}
            open_ids = set(self.leases)
        for rid, raw in self.discover(self.types):
            root = raw.resolve()
            if root.is_dir() and not ignored(root):
                sources.setdefault(root, set()).add(rid)
                if rid.startswith("article_") or rid in open_ids:
                    recursive.add(root)
        for root, ids in sources.items():
            for directory in git_directories(root):
                git.setdefault(directory, set()).update(ids)
        return sources, git, recursive

    def _run(self):
        rebuild = threading.Event()

        def overflow():
            rebuild.set()
            self.refresh.set()

        try:
            while not self.stopped.is_set():
                self.refresh.clear()
                try:
                    sources, git, recursive = self._locations()
                    watcher = self.watcher
                    if (watcher is None or sources != watcher.sources or git != watcher.git
                            or recursive != watcher.recursive_roots or rebuild.is_set()
                            or not watcher.status()["ready"]):
                        if watcher:
                            watcher.stop()
                        rebuild.clear()
                        watcher = SourceWatcher(sources, git, recursive, publish_files, overflow, self.refresh.set)
                        self.watcher = watcher
                        watcher.start()
                        while watcher._thread.is_alive() and not watcher.status()["ready"]:
                            if self.stopped.wait(.05):
                                return
                        for root in recursive:
                            for rid in sources[root]:
                                publish_files(rid)
                    watcher.scan_unwatched()
                except Exception:
                    LOGGER.exception("Cannot reconcile registered content file watches")
                if not self.stopped.is_set():
                    self.refresh.wait(SCAN_SECONDS)
        finally:
            if self.watcher:
                self.watcher.stop()

    def status(self):
        watcher = self.watcher
        if watcher:
            return watcher.status()
        return {"ready": False, "watch_count": 0, "watch_limit": WATCH_LIMIT, "scan_roots": 0}

    def stop(self):
        self.stopped.set()
        self.refresh.set()
        if self.listener:
            self.listener.close()
        self.thread.join()
