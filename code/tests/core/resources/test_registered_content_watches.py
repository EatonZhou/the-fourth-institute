"""File coverage of the registered article/repo projection."""
from itertools import count
import time

from management_portal.notifications import content_files as files


def test_watcher_recovers_callback_failure_and_observes_symlink_entry(tmp_path):
    import sys
    import pytest
    if not sys.platform.startswith("linux"):
        pytest.skip("requires inotify")

    observed = []
    recovered = []

    def changed(path):
        if not observed:
            observed.append(path)
            raise OSError("projection store unavailable")
        observed.append(path)

    watcher = files.RecursiveFileChangeWatcher([tmp_path], changed, lambda: recovered.append(True))
    watcher.start()
    try:
        wait_until(lambda: watcher.status()["ready"])
        (tmp_path / "initial").touch()
        wait_until(lambda: recovered)
        cycle = tmp_path / "self"
        cycle.symlink_to(cycle.name)
        wait_until(lambda: str(cycle) in observed)
        assert watcher.status()["ready"]
    finally:
        watcher.stop()
    assert not watcher.status()["ready"]


def test_watcher_handles_descriptor_above_select_limit(monkeypatch):
    import os
    import sys
    import threading
    from types import SimpleNamespace
    import pytest
    if not sys.platform.startswith("linux"):
        pytest.skip("requires inotify")
    import fcntl
    import resource
    from management_portal.notifications import file_watch

    if resource.getrlimit(resource.RLIMIT_NOFILE)[0] <= 1024:
        pytest.skip("low process descriptor limit")
    read_fd, write_fd = os.pipe()
    try:
        def init(flags):
            return fcntl.fcntl(read_fd, fcntl.F_DUPFD_CLOEXEC, 1024)
        monkeypatch.setattr(file_watch.ctypes, "CDLL", lambda *a, **kw: SimpleNamespace(
            inotify_init1=init, inotify_add_watch=lambda *args: 1))
        refresh = threading.Event()
        watcher = files.RecursiveFileChangeWatcher([], lambda path: None, refresh.set)
        watcher.start()
        try:
            os.write(write_fd, watcher._EVENT.pack(-1, watcher._IN_Q_OVERFLOW, 0, 0))
            assert refresh.wait(2), watcher.status()
        finally:
            watcher.stop()
    finally:
        os.close(read_fd)
        os.close(write_fd)


def wait_until(condition):
    deadline = time.monotonic() + 4
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(.015)


def test_watch_policy_follows_open_repo_and_new_directories(tmp_path):
    article, repo = tmp_path / "article", tmp_path / "repo"
    for root in (article, repo):
        (root / "src").mkdir(parents=True)
    git = repo / ".git"
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "objects").mkdir()
    (article / "node_modules").mkdir()
    changes = []

    def install(recursive):
        watcher = files.SourceWatcher({article: {"article_a"}, repo: {"repo_b"}}, {git: {"repo_b"}},
                                      recursive, changes.append, lambda: None, lambda: None)
        descriptors = count(1)
        def add_watch(fd, path, mask):
            return next(descriptors)
        for root in (article, repo, git):
            watcher._add_tree(root, add_watch)
        return watcher, add_watch

    watcher, add = install({article})
    assert watcher.status()["watch_count"] == 6
    nested = repo / "src" / "nested"
    nested.mkdir()
    watcher._add_tree(nested, add)
    assert watcher.status()["watch_count"] == 6
    watcher._change(git / "refs" / "heads" / "main")
    assert changes == ["repo_b"]
    watcher, add = install({article, repo})
    assert nested in watcher._watch_by_path
    deep = nested / "deep"
    deep.mkdir()
    watcher._add_tree(deep, add)
    assert deep in watcher._watch_by_path
    changes.clear()
    watcher._change(deep / "external")
    assert changes == ["repo_b"]


def test_cancelled_fallback_scan_never_publishes_partial_digest(tmp_path):
    import threading

    changes = []
    watcher = files.SourceWatcher({tmp_path: {"article_a"}}, {}, {tmp_path}, changes.append,
                                  lambda: None, lambda: None, limit=1)
    stop = threading.Event()
    def interrupted(path, root):
        yield path, []
        stop.set()
        yield path, ["unfinished"]
    watcher._directories = interrupted
    watcher.scan_unwatched(stop=stop)
    assert not changes and not watcher.snapshots


def test_scan_covers_capped_nested_files_without_repeat_invalidations(tmp_path):
    root = tmp_path / "source"
    folder = root / "deep"
    folder.mkdir(parents=True)
    doc = folder / "text"
    doc.write_text("before")
    changes = []
    watcher = files.SourceWatcher({root: {"article_a"}}, {}, {root}, changes.append,
                                  lambda: None, lambda: None, limit=1)
    watcher.start()
    try:
        wait_until(lambda: watcher.status()["ready"])
        assert watcher.status()["watch_count"] <= 1
        assert watcher.status()["scan_roots"] == 1
        watcher.scan_unwatched()
        changes.clear()
        watcher.scan_unwatched()
        assert changes == []
        doc.write_text("new text")
        watcher.scan_unwatched()
        assert changes == ["article_a"]
    finally:
        watcher.stop()


def test_excludes_registrations_nested_inside_ignored_roots(tmp_path):
    (tmp_path / "env").mkdir()
    (tmp_path / "env" / "pyvenv.cfg").touch()
    for folder in ("archive/project", ".tmp/plugins", "node_modules/lib", "env/pkg"):
        assert files.ignored(tmp_path / folder)
    assert not files.ignored(tmp_path / "sources")


def test_view_lease_promotes_only_authorized_repo_then_expires(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from management_portal import permission_system

    authorized = "repo_123456789abc"
    denied = "repo_123456789abd"
    ids = {authorized, denied}
    def visible(actor, action, argument, requested):
        assert (actor, action, argument, requested) == ("viewer", "ResolveResource", "address", ids)
        return {authorized}
    monkeypatch.setattr(permission_system, "permitted_ids", visible)
    monkeypatch.setattr(files.NatsNotificationListener, "start", lambda self: None)
    monkeypatch.setattr(files.RegisteredFileEvents, "_run", lambda self: None)
    events = files.RegisteredFileEvents({"repo"}, lambda types: [(authorized, tmp_path), (denied, tmp_path / "other")])
    (tmp_path / "other").mkdir()
    try:
        def publish(subject, payload):
            events._interest(SimpleNamespace(subject=subject, payload=payload))
        monkeypatch.setattr(files, "get_notification_publisher", lambda: SimpleNamespace(publish=publish))
        assert events._locations()[2] == set()
        from management_portal.web.asgi import renew_open_repos
        renew_open_repos("viewer", ids)
        assert events._locations()[2] == {tmp_path}
        events.leases[authorized] = 0
        assert events._locations()[2] == set()
    finally:
        events.stop()
