"""测试目录的增量索引与并发刷新。

:module: resource.index-search
:design: decision_8dc6b3d03ca7
:risk: no-external-side-effects
"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import threading

import pytest

from management_portal.features.test_framework import catalog, catalog_source, resource_index
from management_portal.society_service.shared.resource_index_refresh import AdapterLayer
from management_portal.society_service.shared.resource_index_store import IndexStore


@pytest.fixture
def sources(tmp_path, monkeypatch):
    root = tmp_path / "code"
    directory = root / "tests" / "cases"
    directory.mkdir(parents=True)
    monkeypatch.setattr(catalog, "ROOT", root)
    monkeypatch.setattr(resource_index, "ROOT", root)
    (directory / "test_first.py").write_text('def test_first():\n    """First"""\n')
    (directory / "test_other.py").write_text('def test_other(): pass\n')
    return directory


def _layer():
    return AdapterLayer(IndexStore(), [resource_index.TestCatalogAdapter()], start_worker=False)


def _assert_full_equivalent(store):
    rows, state = resource_index.TestCatalogAdapter().scan()
    assert not state["resource_errors"]
    assert sorted(rows, key=lambda row: row["resource_id"]) == store.records_for_adapter("test")


def test_delta_updates_only_changed_cases_and_preserves_durable_rows(sources, monkeypatch):
    """更新一个用例只投影一个摘要，恢复原时间的同长编辑、增删和重复事件均可核对。"""
    layer = _layer()
    store = layer.store
    file = sources / "test_first.py"
    rows = []
    original = resource_index.resource_record

    def record(**kwargs):
        rows.append(kwargs["resource_id"])
        return original(**kwargs)

    monkeypatch.setattr(resource_index, "resource_record", record)
    assert layer.refresh_now("test")["upserted"] == 2

    def versions():
        with store.database.read() as conn:
            return dict(conn.execute("SELECT resource_id, xmin::text FROM resource_index_records").fetchall())

    before = versions()
    rows.clear()
    timestamp = file.stat()
    file.write_text('def test_first():\n    """Later"""\n')
    os.utime(file, ns=(timestamp.st_atime_ns, timestamp.st_mtime_ns))
    delta = layer.refresh_now("test")
    assert delta["incremental"] and delta["upserted"] == 1
    assert rows == delta["upserted_ids"]
    assert store.internal_get(rows[0])["title"] == "Later"
    after = versions()
    assert [rid for rid in before if before[rid] != after[rid]] == rows
    rows.clear()
    assert not layer.refresh_now("test", paths=[str(file)], force=True)["changed"]
    assert not layer.refresh_now("test")["changed"]
    assert not rows and versions() == after

    added = sources / "test_more.py"
    added.write_text("def test_added(): pass\n")
    assert layer.refresh_now("test", paths=[str(added)], force=True)["upserted"] == 1
    file.unlink()
    assert layer.refresh_now("test")["deleted"] == 1
    _assert_full_equivalent(IndexStore())


def test_catalog_moves_global_pins_and_changed_projects_survive_restart(sources, monkeypatch):
    """移动、跨文件合并、项目归属变化及停机期间的修改按完整目录计算。"""
    projects = ["alpha"]
    monkeypatch.setattr(resource_index, "portal_project_ids", lambda: list(projects))
    layer = _layer()
    pin = "test_123456789abc"
    pins = sources / "case_ids.json"
    ids = {"tests/cases/test_first.py::test_first": pin}
    pins.write_text(json.dumps({"ids": ids}))
    layer.refresh_now("test")
    moved = sources / "test_moved.py"
    (sources / "test_first.py").rename(moved)
    assert layer.refresh_now("test", paths=[str(moved)], force=True)["upserted_ids"] == [pin]
    assert layer.store.internal_get(pin)["source"]["path"] == str(moved)
    ids["tests/cases/test_other.py::test_other"] = pin
    pins.write_text(json.dumps({"ids": ids}))
    assert layer.refresh_now("test")["deleted"] == 1
    assert layer.store.internal_get(pin)["attributes"]["implementation_count"] == 2
    projects[:] = ["beta"]
    layer.refresh_now("test")
    assert layer.store.internal_get(pin)["attributes"]["project_ids"] == ["beta"]
    _assert_full_equivalent(layer.store)
    reopened = _layer()
    assert not reopened.refresh_now("test")["changed"]
    moved.write_text("def test_another(): pass\n")
    assert reopened.refresh_now("test")["changed"]
    _assert_full_equivalent(reopened.store)


def test_invalid_file_preserves_its_cases_and_recovers(sources):
    """损坏的源码保留该文件的旧摘要，映射损坏拒绝整次替换，修好后再按目录收敛。"""
    layer = _layer()
    file = sources / "test_first.py"
    file.write_text("def test_first(): pass\ndef test_more(): pass\n")
    layer.refresh_now("test")
    before = layer.store.records_for_adapter("test")
    file.write_text("def test_first(:\n")
    assert layer.refresh_now("test")["resource_error_count"] == 1
    assert layer.store.records_for_adapter("test") == before
    file.write_text("def test_first(): pass\n")
    assert layer.refresh_now("test")["deleted"] == 1
    before = layer.store.records_for_adapter("test")
    pins = sources / "case_ids.json"
    pins.write_text("{")
    with pytest.raises(catalog.CatalogError):
        layer.refresh_now("test", paths=[str(pins)])
    assert layer.store.records_for_adapter("test") == before
    pins.unlink()
    layer.refresh_now("test")
    _assert_full_equivalent(layer.store)


def test_index_and_catalog_share_one_cold_build_and_pick_up_waiting_edit(sources, monkeypatch):
    """同目录并发冷读只构建一次，等待者在建成后重新核对输入。"""
    entered, release = threading.Event(), threading.Event()
    original = catalog_source.parse_source
    calls = []

    def parse(path, relative):
        parsed = original(path, relative)
        calls.append(relative)
        if len(calls) == 1:
            entered.set()
            assert release.wait(5)
        return parsed

    monkeypatch.setattr(catalog_source, "parse_source", parse)
    root = sources.parents[1]
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(catalog_source.build_catalog, root)
        try:
            assert entered.wait(5)
            second = pool.submit(catalog_source.build_catalog, root)
            (sources / "test_first.py").write_text("def test_replaced(): pass\n")
        finally:
            release.set()
        assert "tests/cases/test_first.py::test_first" in first.result().discovered
        assert "tests/cases/test_first.py::test_replaced" in second.result().discovered
    assert calls.count("tests/cases/test_other.py") == 1
    assert calls.count("tests/cases/test_first.py") == 2


def test_catalog_change_queued_during_scan_cannot_be_lost(sources, monkeypatch):
    """第一次快照等待时同一适配器接收多次变化，后续单批投影最后一次编辑。"""
    entered, release = threading.Event(), threading.Event()
    adapter = resource_index.TestCatalogAdapter()
    original = adapter.scan

    def paused():
        snapshot = original()
        entered.set()
        assert release.wait(5)
        return snapshot

    monkeypatch.setattr(adapter, "scan", paused)
    seen = []
    layer = AdapterLayer(IndexStore(), [adapter], merge_seconds=0,
                         on_projection_changed=lambda _, result: seen.append(result))
    try:
        assert entered.wait(5)
        file = sources / "test_first.py"
        for name in ("Intermediate", "Last"):
            file.write_text(f'def test_first():\n    """{name}"""\n')
            layer.request_refresh(["test"], force=True, paths=[str(file)])
        release.set()
        assert layer.wait(["test"], timeout=8)
        assert [item["upserted"] for item in seen] == [2, 1]
        assert seen[-1]["incremental"]
        _assert_full_equivalent(layer.store)
    finally:
        release.set()
        layer.stop()


def test_feature_inference_follows_all_statement_suites(sources):
    """异常处理、模式匹配、类与异步函数中的功能导入仍参与目录投影。"""
    path = sources / "test_suites.py"
    path.write_text("""
class TestImports:
    async def test_suites(self):
        try:
            pass
        except ValueError:
            from management_portal.features import paper
        match self:
            case _:
                import management_portal.features.test_framework.catalog
""")
    assert set(catalog_source.parse_source(path, path.name).features) == {"paper", "test_framework"}


def test_abandoned_change_and_later_edit_require_all_outstanding_deltas(sources):
    """未提交的扫描不能成为下一次增量的比较依据。"""
    layer = _layer()
    layer.refresh_now("test")
    store = layer.store
    file = sources / "test_first.py"
    file.write_text('def test_first():\n    """Unpublished"""\n')
    adapter = layer.adapters["test"]
    abandoned = adapter.scan_changes((str(file),), store.adapter_records_snapshot("test"),
                                     store.adapter_source_state("test"))
    assert len(abandoned.upserts) == 1
    other = sources / "test_other.py"
    other.write_text('def test_other():\n    """Next"""\n')
    result = layer.refresh_now("test", paths=[str(other)], force=True)
    assert result["upserted"] == 2
    _assert_full_equivalent(store)


def test_non_catalog_implementation_timestamp_participates_in_reconcile(sources):
    """显式声明的外部实现文件即使不属于 pytest 发现范围也更新来源时间。"""
    layer = _layer()
    implementation = sources / "example.py"
    implementation.touch()
    entry = {
        "id": "test_123456789abc", "key": "example", "title": "Example",
        "module": "platform.core", "importance": "P2", "aspects": ["functional"],
        "implementations": [{"id": "impl-example", "runner": "pytest",
                             "entrypoint": "tests/cases/example.py::test_example",
                             "source": "tests/cases/example.py"}],
    }
    (sources / "spec_design_cases.json").write_text(json.dumps({"cases": [entry]}))
    layer.refresh_now("test")
    os.utime(implementation, (1_700_000_000, 1_700_000_000))
    assert layer.refresh_now("test")["upserted_ids"] == [entry["id"]]
    _assert_full_equivalent(layer.store)


def test_force_validates_current_projection_without_copying_history(sources, monkeypatch):
    """强制全扫仍修复陈旧摘要，无恢复钩子的适配器无需复制历史。"""
    layer = _layer()
    store = layer.store
    layer.refresh_now("test")
    record = store.records_for_adapter("test")[0]
    store.apply(resource_index.ChangeSet("test", upserts=({**record, "title": "Stale"},)))

    def unexpected_copy(adapter):
        pytest.fail(f"unnecessary full history for {adapter}")

    monkeypatch.setattr(store, "records_for_adapter", unexpected_copy)
    assert layer.refresh_now("test", force=True)["upserted_ids"] == [record["resource_id"]]
    assert store.internal_get(record["resource_id"])["title"] == record["title"]
