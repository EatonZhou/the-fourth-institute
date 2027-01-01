"""File and discussion invalidations at the business projection subscription."""
from tests.support.repo_case import repo_case_path  # noqa: F401 - disposable tmp_path
import queue
import subprocess
import time

import pytest

from management_portal.features.article import comments
from management_portal.notifications import bus
from tests.support.feature_storage_installation_support import configured, runtime  # noqa: F401


ARTICLE = "article_123456789abc"
REPO = "repo_123456789abc"


@pytest.fixture
def events(monkeypatch):
    monkeypatch.setattr(bus, "nats_enabled", lambda: False)
    inbox = queue.Queue()
    unsubscribe = bus.get_notification_hub().subscribe(lambda event: inbox.put(event.subject))
    try:
        yield inbox
    finally:
        unsubscribe()


def expect_files(inbox, *ids):
    pending = {f"portal.projection.changed.{rid.split('_')[0]}_files.{rid}" for rid in ids}
    deadline = time.monotonic() + 5
    while pending:
        pending.discard(inbox.get(timeout=max(.01, deadline - time.monotonic())))


def test_direct_worktree_and_shared_git_refs(configured, tmp_path, events, monkeypatch):
    from management_portal.resources import registry_store
    from management_portal.features.article import files
    from management_portal.features.repo import workspace_files
    from management_portal.society_service.shared.resource_index_refresh import AdapterLayer
    from management_portal.society_service.shared.resource_index_store import IndexStore, install_index_schema
    from management_portal.workbench.integration.resource_index_registries import ResourceRegistryAdapter

    store = registry_store.RegistryStore()
    monkeypatch.setattr(registry_store, "_STORES", {"process": store})
    store.install()
    from management_portal.resources.tool_storage import install_tool_storage
    from management_portal.resources.resource_types import ResourceTypeStateStore
    ResourceTypeStateStore().install()
    install_tool_storage()
    install_index_schema()
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    git = ["git", "-C", str(tmp_path), "-c", "user.name=test", "-c", "user.email=test@localhost"]
    subprocess.run(git + ["commit", "--allow-empty", "-qm", "init"], check=True)
    tree = tmp_path.parent / "linked"
    subprocess.run(git + ["worktree", "add", "-qb", "alternate", str(tree)], check=True)
    paper = tree / "paper"
    paper.mkdir()
    with store.writer("article", "repo") as writer:
        writer.put("article", ARTICLE, {"id": ARTICLE, "roots": [{"path": str(paper)}]})
        writer.put("repo", REPO, {"id": REPO, "checkouts": [{"path": str(tree)}]})
    files.create_article_entry(ARTICLE, "initial.tex", "file")
    workspace_files.create_repo_entry(REPO, "figures", kind="directory")
    expect_files(events, ARTICLE, REPO)
    with pytest.raises(FileExistsError):
        files.create_article_entry(ARTICLE, "initial.tex", "file")
    assert events.empty()
    from management_portal.notifications import content_files
    service = AdapterLayer(IndexStore(), [ResourceRegistryAdapter()])
    hub = bus.get_notification_hub()
    monkeypatch.setattr(content_files, "get_notification_publisher", lambda: hub)
    unsubscribe = hub.subscribe(service._content_files._interest)
    try:
        content_files.publish_open_repos([REPO])
        expect_files(events, ARTICLE, REPO)
        subprocess.run(["tee", str(paper / "note.tex")], input=b"external edit",
                       stdout=subprocess.DEVNULL, check=True)
        expect_files(events, ARTICLE, REPO)
        assert files.read_article_file(ARTICLE, "note.tex")["content"] == "external edit"
        # Wait for the remaining create/close events before testing a ref-only change.
        while True:
            try:
                events.get(timeout=.12)
            except queue.Empty:
                break
        subprocess.run(git + ["branch", "new-ref"], check=True)
        expect_files(events, ARTICLE, REPO)
    finally:
        unsubscribe()
        service.stop()


def test_comment_event_only_after_outer_commit(configured, events, monkeypatch):
    comments.install()
    monkeypatch.setattr(comments.article_files, "read_article_file",
                        lambda *_: {"content": "abc", "path": "main.tex"})
    payload = {"action": "create", "text": "review", "path": "main.tex", "quote": "a", "start": 0, "end": 1}
    with pytest.raises(RuntimeError):
        with comments.database().transaction():
            comments.mutate(ARTICLE, "alice", payload)
            raise RuntimeError()
    assert events.empty()
    with comments.database().transaction():
        comments.mutate(ARTICLE, "alice", payload)
        assert events.empty()
    assert events.get(timeout=1) == "portal.projection.changed.article_comments." + ARTICLE
    assert len(comments.list_threads(ARTICLE)) == 1
