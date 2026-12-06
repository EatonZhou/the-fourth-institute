"""
:module: resource.service
"""
from tests.support.runtime_configuration_support import configure_runtime, configure_option, configured_runtime, configured_option, configure_instance_name
import threading
from concurrent.futures import ThreadPoolExecutor

from management_portal.workbench.integration import resource_index_backend as backend
from management_portal.resources import resource_index_records; from management_portal.society_service.shared import resource_index_refresh
from tests.support.resource_index_backend_test_support import _record


def test_wait_includes_a_direct_refresh(isolated_portal_case):
    """刷新等待包含直接启动的刷新

    直接刷新同样等待提交完成。
    """
    entered, release = threading.Event(), threading.Event()
    class Adapter:
        name = "resource_registry"
        def fingerprint(self):
            return "source"
        def scan(self):
            entered.set()
            assert release.wait(3)
            return [], {}
    with isolated_portal_case():
        layer = resource_index_refresh.AdapterLayer(backend.IndexStore(), [Adapter()], start_worker=False)
        with ThreadPoolExecutor(1) as pool:
            refreshing = pool.submit(layer.refresh_now, "resource_registry", force=True)
            try:
                assert entered.wait(2)
                assert not layer.wait(timeout=0)
            finally:
                release.set()
            refreshing.result()
        assert layer.wait(timeout=0)
        layer.stop()


def test_wait_does_not_follow_later_refresh_batches(isolated_portal_case, monkeypatch):
    """刷新等待不被后到批次延长"""
    entered, release = threading.Event(), threading.Event()
    later, release_later, waiting = threading.Event(), threading.Event(), threading.Event()
    configure_runtime(watch_filesystem=False)

    class Adapter:
        name = "resource_registry"
        scans = 0

        def fingerprint(self):
            return str(self.scans)

        def scan(self):
            self.scans += 1
            if self.scans == 1:
                entered.set()
                assert release.wait(5)
            else:
                later.set()
                assert release_later.wait(5)
            return [], {}

    with isolated_portal_case():
        layer = resource_index_refresh.AdapterLayer(backend.IndexStore(), [Adapter()])
        original_wait = layer._condition.wait
        def wait(timeout=None):
            if threading.current_thread().name.startswith("barrier"):
                waiting.set()
            return original_wait(timeout)
        monkeypatch.setattr(layer._condition, "wait", wait)
        try:
            assert entered.wait(2)
            with ThreadPoolExecutor(1, thread_name_prefix="barrier") as pool:
                result = pool.submit(layer.wait, timeout=3)
                assert waiting.wait(2)
                layer.request_refresh(force=True)
                release.set()
                assert later.wait(2)
                assert result.result(timeout=1)
        finally:
            release.set()
            release_later.set()
            layer.stop()


def test_short_change_burst_has_one_refresh(isolated_portal_case, monkeypatch):
    """密集资源变化合并为一次刷新"""
    configure_runtime(watch_filesystem=False)
    class Adapter:
        name = "resource_registry"
        scans = 0
        def fingerprint(self):
            return "source"
        def scan(self):
            self.scans += 1
            return [], {}
    with isolated_portal_case():
        adapter = Adapter()
        layer = resource_index_refresh.AdapterLayer(backend.IndexStore(), [adapter], merge_seconds=.2)
        try:
            for _ in range(50):
                layer.request_refresh(force=True)
            assert layer.wait(timeout=3)
            assert adapter.scans == 1
        finally:
            layer.stop()


def test_cold_start_fast_adapter_commits_while_slow_scan_is_blocked(
    isolated_portal_case, monkeypatch,
):
    """冷启动的快源在慢源阻塞期间独立发布"""
    entered, release = threading.Event(), threading.Event()
    articles_entered = threading.Event()
    configure_runtime(watch_filesystem=False)

    class Knowledge:
        name = "project_knowledge"

        def fingerprint(self):
            return "knowledge"

        def scan(self):
            entered.set()
            assert release.wait(5)
            return [], {}

    class Articles:
        name = "resource_registry"

        def fingerprint(self):
            return "registered"

        def scan(self):
            articles_entered.set()
            return [_record("article_3067381f9309", "article", adapter=self.name)], {}

    with isolated_portal_case():
        store = backend.IndexStore()
        store.publish_snapshot("resource_registry", [
            _record("article_3067381f9309", "article", adapter="resource_registry", title="cached"),
        ], {})
        layer = resource_index_refresh.AdapterLayer(store, [Knowledge(), Articles()])
        try:
            assert entered.wait(2)
            assert articles_entered.wait(2)
            assert layer.wait([Articles.name], timeout=2)
            assert not layer.wait(timeout=0)
            assert store.internal_get("article_3067381f9309")["title"] != "cached"
            assert "project_knowledge" in layer.status()["running_adapters"]
            release.set()
            assert layer.wait(timeout=3)
            assert articles_entered.is_set()
            assert store.internal_get("article_3067381f9309")["resource_type"] == "article"
        finally:
            release.set()
            layer.stop()


def test_changes_during_a_scan_are_coalesced_and_committed_sequentially(
    isolated_portal_case, monkeypatch,
):
    """扫描期间多次变更合并后串行提交最新结果"""
    entered, release = threading.Event(), threading.Event()
    configure_runtime(watch_filesystem=False)

    class Articles:
        name = "resource_registry"
        title = "original"
        scans = 0
        active = 0
        maximum_active = 0

        def fingerprint(self):
            return self.title

        def scan(self):
            self.active += 1
            self.maximum_active = max(self.maximum_active, self.active)
            self.scans += 1
            title = self.title
            if self.scans == 1:
                entered.set()
                assert release.wait(5)
            self.active -= 1
            return [_record("article_3067381f9309", "article", adapter=self.name, title=title)], {}

    with isolated_portal_case():
        store = backend.IndexStore()
        class Peer:
            name = "peer"

            def fingerprint(self):
                return "peer"

            def scan(self):
                return [], {}

        adapter = Articles()
        layer = resource_index_refresh.AdapterLayer(store, [adapter, Peer()])
        try:
            assert entered.wait(2)
            for title in ("intermediate", "latest"):
                adapter.title = title
                layer.request_refresh([adapter.name], force=True)
            layer.request_refresh(["peer"], force=True)
            assert layer.wait(["peer"], timeout=2)
            assert adapter.scans == 1
            release.set()
            assert layer.wait(timeout=3)
            assert store.internal_get("article_3067381f9309")["title"] == "latest"
            assert adapter.maximum_active == 1
            assert adapter.scans == 2
        finally:
            release.set()
            layer.stop()


def test_unregistration_fences_an_inflight_scan_even_before_first_indexing(isolated_portal_case):
    """注销立即撤下索引条目，先前启动的扫描不能重新发布已删除身份"""
    import pytest
    for already_indexed in (False, True):
        with isolated_portal_case():
            entered, release = threading.Event(), threading.Event()
            rid = "repo_123456789abc"
            record = _record(rid, "repo", adapter="resource_registry")
            class Adapter:
                name = "resource_registry"
                resource_types = ("repo",)
                def fingerprint(self):
                    return "source"
                def scan(self):
                    entered.set()
                    assert release.wait(3)
                    return [record], {}
            store = backend.IndexStore()
            layer = resource_index_refresh.AdapterLayer(store, [Adapter()], start_worker=False)
            try:
                if already_indexed:
                    store.apply(resource_index_records.ChangeSet("resource_registry", upserts=(record,)))
                with ThreadPoolExecutor(1) as pool:
                    running = pool.submit(layer.refresh_now, "resource_registry", force=True)
                    try:
                        assert entered.wait(2)
                        layer.project_unregistered("repo", rid)
                        with pytest.raises(KeyError):
                            store.internal_get(rid)
                    finally:
                        release.set()
                    running.result()
                with pytest.raises(KeyError):
                    store.internal_get(rid)
            finally:
                layer.stop()


def test_unregistration_of_type_with_multiple_sources(isolated_portal_case):
    """两种 Review 来源都能注销；各来源的旧扫描不能使身份复活。"""
    import pytest

    class Reviews:
        resource_types = ("review",)
        def __init__(self, name):
            self.name = name

    for indexed_owner in (None, "project_knowledge", "paper_review"):
        with isolated_portal_case():
            store = backend.IndexStore()
            adapters = [Reviews("project_knowledge"), Reviews("paper_review")]
            layer = resource_index_refresh.AdapterLayer(store, adapters, start_worker=False)
            rid, other_id = "review_123456789abc", "review_987654321abc"
            try:
                if indexed_owner:
                    store.apply(resource_index_records.ChangeSet(indexed_owner, upserts=(
                        _record(rid, "review", adapter=indexed_owner),
                    )))
                store.apply(resource_index_records.ChangeSet("project_knowledge", upserts=(
                    _record(other_id, "review", adapter="project_knowledge"),
                )))
                generation = store.generation()
                result = layer.project_unregistered("review", rid)
                assert result["deleted"] == bool(indexed_owner)
                for adapter in adapters:
                    # Model a scan that captured the source before the deletion,
                    # including a source whose first projection was still pending.
                    result = store.apply(resource_index_records.ChangeSet(adapter.name, upserts=(
                        _record(rid, "review", adapter=adapter.name),
                    )), scan_started_generation=generation)
                    assert result["upserted"] == 0
                    assert result["resource_error_count"] == 0
                with pytest.raises(KeyError):
                    store.internal_get(rid)
                assert store.internal_get(other_id)["resource_id"] == other_id
            finally:
                layer.stop()

def test_publication_and_notification_are_serial_across_sources(isolated_portal_case, monkeypatch):
    """一个来源的提交和通知完成后才能发布下一来源。"""
    configure_runtime(watch_filesystem=False)
    notifying, second_scanned, release = threading.Event(), threading.Event(), threading.Event()
    order = []
    reports = {}

    def capture_timing(label, duration, **details):
        if label == "resource index refresh":
            reports[details["adapter"]] = details

    monkeypatch.setattr(resource_index_refresh.timing, "report_slow", capture_timing)

    class Adapter:
        def __init__(self, name):
            self.name = name

        def fingerprint(self):
            return self.name

        def scan(self):
            if self.name == "second":
                assert notifying.wait(3)
                second_scanned.set()
            return [], {"projection_signature": self.name}

    def notify(name, result):
        order.append(("notify", name))
        if name == "first":
            notifying.set()
            release.wait(3)
        order.append(("done", name))

    with isolated_portal_case():
        store = backend.IndexStore()
        publish = store.publish_snapshot

        def record_publish(name, *args, **kwargs):
            order.append(("write", name))
            return publish(name, *args, **kwargs)

        monkeypatch.setattr(store, "publish_snapshot", record_publish)
        layer = resource_index_refresh.AdapterLayer(store, [Adapter("first"), Adapter("second")],
                                                   on_projection_changed=notify)
        try:
            assert second_scanned.wait(3)
            assert not layer.wait(["second"], timeout=.05)
            release.set()
            assert layer.wait(timeout=3)
            assert reports["first"]["commit"] >= .04
            assert reports["second"]["publish_lock_wait"] >= .04
            assert order == [(action, name) for name in ("first", "second")
                             for action in ("write", "notify", "done")]
        finally:
            release.set()
            layer.stop()


def test_failed_scan_leaves_other_source_and_retry_available(isolated_portal_case):
    """一个适配器失败只结束该来源的批次，后续刷新仍可成功。"""
    configure_runtime(watch_filesystem=False)

    class Adapter:
        def __init__(self, name, failing):
            self.name, self.failing = name, failing

        def fingerprint(self):
            return self.name

        def scan(self):
            if self.failing:
                raise ValueError("fixture scan failure")
            return [], {}

    with isolated_portal_case():
        bad, good = Adapter("bad", True), Adapter("good", False)
        layer = resource_index_refresh.AdapterLayer(backend.IndexStore(), [bad, good])
        try:
            assert layer.wait(["good"], timeout=3)
            assert not layer.wait(["bad"], timeout=3)
            assert "fixture scan failure" in layer.status()["adapters"]["bad"]["last_error"]
            bad.failing = False
            layer.request_refresh(["bad"], force=True)
            assert layer.wait(timeout=3)
        finally:
            layer.stop()


def test_queued_paths_during_direct_scan_are_published_together(isolated_portal_case):
    """直接刷新占用来源时，队列保留所有路径，由同一后续批次发布。"""
    configure_runtime(watch_filesystem=False)
    entered, release = threading.Event(), threading.Event()
    batches = []

    class Adapter:
        def __init__(self, name):
            self.name = name
            self.block = False

        def fingerprint(self):
            return self.name

        def scan(self):
            if self.block:
                entered.set()
                assert release.wait(5)
            return [], {}

        def scan_changes(self, paths, records, state):
            batches.append(tuple(paths))
            return resource_index_records.ChangeSet(self.name)

    with isolated_portal_case():
        source, peer = Adapter("source"), Adapter("peer")
        layer = resource_index_refresh.AdapterLayer(backend.IndexStore(), [source, peer])
        try:
            assert layer.wait(timeout=3)
            source.block = True
            with ThreadPoolExecutor(1) as pool:
                direct = pool.submit(layer.refresh_now, source.name, force=True)
                try:
                    assert entered.wait(2)
                    layer.request_refresh([source.name], paths=["a"])
                    layer.request_refresh([peer.name], force=True)
                    assert layer.wait([peer.name], timeout=2)
                    layer.request_refresh([source.name], paths=["b", "a"])
                    assert not batches
                finally:
                    release.set()
                direct.result(timeout=2)
            assert layer.wait(timeout=2)
            assert batches == [("a", "b")]
        finally:
            release.set()
            layer.stop()


def test_watch_discovery_does_not_hold_publication_lock(isolated_portal_case, monkeypatch, tmp_path):
    """慢源安装目录监听期间，快源可以提交和通知。"""
    entered, release = threading.Event(), threading.Event()
    configure_runtime(watch_filesystem=True)
    reports = {}

    class Watcher:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            pass

        def stop(self):
            pass

        def add_directories(self, directories):
            assert list(directories) == [tmp_path]

    class Adapter:
        resource_types = ()
        def __init__(self, name):
            self.name = name

        def fingerprint(self):
            return self.name

        def scan(self):
            if self.name == "fast":
                assert entered.wait(3)
            return [], {"projection_signature": self.name}

        def watch_directories(self):
            if self.name == "slow":
                entered.set()
                assert release.wait(3)
            return [tmp_path]

    monkeypatch.setattr(resource_index_refresh, "RecursiveFileChangeWatcher", Watcher)
    monkeypatch.setattr(resource_index_refresh.timing, "report_slow",
                        lambda label, seconds, **details: reports.update({details["adapter"]: details})
                        if label == "resource index refresh" else None)
    notified = []
    with isolated_portal_case():
        layer = resource_index_refresh.AdapterLayer(backend.IndexStore(), [Adapter("slow"), Adapter("fast")],
            on_projection_changed=lambda name, result: notified.append(name))
        try:
            assert entered.wait(3)
            assert layer.wait(["fast"], timeout=2)
            assert notified == ["fast"]
            assert not release.wait(.05)
            release.set()
            assert layer.wait(timeout=3)
            assert notified == ["fast", "slow"]
            slow = reports["slow"]
            assert slow["directory_discovery"] >= .05
            for phase in ("scan", "commit", "publish_lock_wait", "directory_discovery", "waited"):
                assert slow[phase] >= 0
            assert abs(sum(slow[k] for k in ("scan", "commit", "publish_lock_wait", "directory_discovery"))
                       - slow["ran"]) < .004
        finally:
            release.set()
            layer.stop()


def test_paper_watch_discovery_shared_per_pass(monkeypatch, tmp_path):
    from management_portal.features.paper import resource_index as paper
    root = tmp_path / "items"
    reviews = root / "2026" / "package" / "reviews"
    reviews.mkdir(parents=True)
    monkeypatch.setattr(paper.paper_store.PAPER_STORE, "items_root", root)
    walks = []
    walk = paper._watch_tree

    def counted(path, **kwargs):
        walks.append(path)
        return walk(path, **kwargs)

    monkeypatch.setattr(paper, "_watch_tree", counted)
    layer = resource_index_refresh.AdapterLayer(None, [paper.PaperManifestAdapter(), paper.PaperReviewAdapter()],
                                               start_worker=False)
    assert reviews in layer._watch_roots()
    reviews.rmdir()
    assert reviews not in layer._watch_roots()
    assert walks == [root, root]


def test_queued_type_refresh_scans_only_selected_registry(monkeypatch, isolated_portal_case):
    from management_portal.workbench.integration.resource_index_registries import ResourceRegistryAdapter

    with isolated_portal_case():
        adapter = ResourceRegistryAdapter()
        calls = []
        scan_types = adapter.scan_types

        def counted(kinds):
            calls.append(set(kinds))
            return scan_types(kinds)

        monkeypatch.setattr(adapter, "scan_types", counted)
        layer = resource_index_refresh.AdapterLayer(backend.IndexStore(), [adapter], reconcile_seconds=3600)
        try:
            assert layer.wait([adapter.name])
            assert calls == [set(adapter.resource_types)]
            calls.clear()
            layer.request_refresh([adapter.name], force=True, resource_type="repo")
            layer.request_refresh([adapter.name], force=True, resource_type="tool")
            assert layer.wait([adapter.name])
            assert set.union(*calls) == {"repo", "tool"}
        finally:
            layer.stop()
