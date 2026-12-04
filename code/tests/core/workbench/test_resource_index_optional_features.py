"""Optional feature removal must leave the ResourceService index usable.

:module: resource.service
"""
import json
import sys

import pytest


def test_article_search_omits_deleted_root_aliases(tmp_path, monkeypatch):
    from management_portal.features.article.resource_index import ArticleRegistryProjection
    from tests.support.instance_test_support import select_instance

    instance = select_instance(monkeypatch, tmp_path / "instance")
    current = instance.area("projects") / "article"
    current.mkdir(parents=True)
    missing = str(tmp_path / "deleted" / "article")
    item = {
        "id": "article_0123456789ab", "canonical_root": "projects:article",
        "roots": [{"path": missing}, {"path": "projects:article"}],
    }
    record = ArticleRegistryProjection().project(item, adapter="resource_registry")
    assert record["attributes"]["canonical_root"] == "projects:article"
    assert "projects:article" in record["search_terms"]
    assert missing not in record["search_terms"]
    assert item["roots"][0]["path"] == missing


PROBE = r"""
import json, sys
from management_portal.features.registry import FEATURES

absent = set(json.loads(sys.argv[1]))
assert not absent.intersection(feature.key for feature in FEATURES)

def left_out(name):
    return any(name == f"management_portal.features.{key}"
               or name.startswith(f"management_portal.features.{key}.") for key in absent)

from management_portal.workbench.integration import resource_index_backend as backend
service = backend.ResourceIndexService(start_worker=False)
adapters = service.adapter_layer.adapters
registry = adapters['resource_registry']
records, state = registry.scan()
assert not state['resource_errors'], state
assert registry.scan_changes([], [], {}).upserts == ()
for name in ('paper', 'paper_review'):
    if name in adapters:
        adapters[name].scan()
        adapters[name].scan_changes([], [], {})
        adapters[name].fingerprint()
print(json.dumps({'adapters': sorted(adapters), 'types': sorted(service.indexed_types()),
                  'registry_types': sorted(registry.resource_types),
                  'loaded_absent': [name for name in sys.modules if left_out(name)]}))
service.adapter_layer.stop()
"""


@pytest.mark.parametrize("absent", [[], ["article"], ["paper"], ["article", "paper"], ["test_framework", "wall"]])
def test_index_initializes_and_reads_with_optional_features(absent, tmp_path):
    """功能缺失或安装时，索引初始化与首次扫描均使用实际参与的适配器。

    :design: decision_8dc6b3d03ca7
    """
    from tests.core.feature_packaging import run_packaged_probe

    result = run_packaged_probe(tmp_path, PROBE, json.dumps(absent), absent=absent)
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(result.stdout.strip().splitlines()[-1])
    assert not data["loaded_absent"]
    assert ("article" in data["registry_types"]) == ("article" not in absent)
    assert "repo" in data["registry_types"]
    assert ("paper" in data["adapters"]) == ("paper" not in absent)
    assert ("paper_review" in data["adapters"]) == ("paper" not in absent)
    assert ("test" in data["adapters"]) == ("test_framework" not in absent)


@pytest.mark.parametrize("broken", ["article", "paper"])
def test_installed_index_feature_with_missing_internal_dependency_fails(broken, tmp_path):
    """已安装功能内部依赖损坏时，索引不得静默当作未安装。

    :design: decision_15aab18c0ab3
    """
    probe = "\nimport importlib.abc, sys\nname = 'management_portal.features.' + sys.argv[1] + ('.registry' if sys.argv[1] == 'article' else '.store')\nclass Broken(importlib.abc.MetaPathFinder):\n    def find_spec(self, fullname, path=None, target=None):\n        if fullname == name:\n            raise ModuleNotFoundError('broken_internal_dependency', name='broken_internal_dependency')\nsys.meta_path.insert(0, Broken())\ntry:\n    from management_portal.workbench.integration.resource_index_backend import ResourceIndexService\n    ResourceIndexService(start_worker=False)\nexcept ModuleNotFoundError as exc:\n    assert exc.name == 'broken_internal_dependency', exc\nelse:\n    raise AssertionError('broken installation was silently ignored')\n"
    from tests.core.feature_packaging import run_packaged_probe

    result = run_packaged_probe(tmp_path, probe, broken)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("feature", ["article", "paper"])
def test_feature_projection_code_invalidates_fingerprint(feature, monkeypatch):
    """功能适配器投影版本变化使持久化索引投影指纹失效。

    :design: decision_8dc6b3d03ca7
    """
    from management_portal.features.paper.resource_index import PaperManifestAdapter
    from management_portal.resources.resource_index_adapters import _adapter_projection_code_fingerprint
    from management_portal.workbench.integration.resource_index_registries import ResourceRegistryAdapter

    adapter = ResourceRegistryAdapter() if feature == "article" else PaperManifestAdapter()
    before = _adapter_projection_code_fingerprint(adapter)
    monkeypatch.setattr(adapter, "projection_version", "version-next", raising=False)
    assert _adapter_projection_code_fingerprint(adapter) != before


@pytest.mark.parametrize("adapter_name", ["paper", "paper_review"])
def test_paper_code_change_rebuilds_unchanged_sources(adapter_name, tmp_path, monkeypatch):
    """单升 Paper 或 Review 的投影版本，只重建对应类型的实际摘要。

    :design: decision_8dc6b3d03ca7
    """
    from management_portal.features.paper import resource_index as paper_resource_index, store as paper_store
    from management_portal.workbench.integration import resource_index_backend as backend
    from management_portal.society_service.shared import resource_index_refresh

    papers = paper_store.PaperStore(tmp_path / "papers")
    package = papers.items_root / "2026" / "example"
    package.mkdir(parents=True)
    paper_id = "paper_0123456789ab"
    review_id = "review_0123456789ab"
    (package / "manifest.json").write_text(json.dumps({
        "paper_id": paper_id, "paper_key": paper_id, "title": "Original",
        "source": {"created_at": 100, "updated_at": 200}, "files": {}, "relations": {},
    }))
    reviews = package / "reviews"
    reviews.mkdir()
    (reviews / (review_id + ".md")).write_text(
        f"---\nreview_id: {review_id}\npaper_id: {paper_id}\n---\n# Original\n\nBody\n")
    monkeypatch.setattr(paper_store, "PAPER_STORE", papers)
    adapters = [paper_resource_index.PaperManifestAdapter(), paper_resource_index.PaperReviewAdapter()]
    store = backend.IndexStore()
    layer = resource_index_refresh.AdapterLayer(store, adapters, start_worker=False)
    try:
        for adapter in adapters:
            layer.refresh_now(adapter.name)
            assert [r["title"] for r in store.records_for_adapter(adapter.name)] == ["Original"]
        before = {adapter.name: store.adapter_source_state(adapter.name)["projection_code_fingerprint"]
                  for adapter in adapters}
        scans = []
        monkeypatch.setattr(resource_index_refresh, "_find_source_changes", lambda _: {
            "changed": [], "missing": [], "resolved": {},
        })
        for adapter in adapters:
            original_scan = adapter.scan

            def scan(name=adapter.name, original=original_scan):
                scans.append(name)
                return original()

            monkeypatch.setattr(adapter, "scan", scan)
        changed = next(adapter for adapter in adapters if adapter.name == adapter_name)
        method = "_record_for_paper" if adapter_name == "paper" else "_record_for_review"
        original = getattr(changed, method)
        monkeypatch.setattr(changed, method, lambda *args: {**original(*args), "title": "Reprojected"})
        monkeypatch.setattr(changed, "projection_version", "version-next", raising=False)
        for adapter in adapters:
            layer.refresh_now(adapter.name)
            assert [r["title"] for r in store.records_for_adapter(adapter.name)] == [
                "Reprojected" if adapter is changed else "Original",
            ]
            assert (store.adapter_source_state(adapter.name)["projection_code_fingerprint"]
                    != before[adapter.name]) is (adapter is changed)
        assert layer.refresh_now(adapter_name)["changed"] is False
        assert scans == [adapter_name]
    finally:
        layer.stop()


@pytest.mark.parametrize("saved_kind", ["current", "legacy", "unknown", "offline-edit"])
def test_index_restart_reuses_unchanged_output_and_bounds_reprojection(saved_kind, tmp_path, monkeypatch):
    """从 PostgreSQL 重开索引后按类型处理旧指纹和停机修改。"""
    from knowledge_board_lan import knowledge_source
    from skill_board_lan import skill_backend
    from management_portal.features.paper import resource_index as paper_index, store as paper_store
    from management_portal.resources import resource_index_adapters, resource_index_knowledge
    from management_portal.society_service.shared import resource_index_refresh as refresh
    from management_portal.workbench.integration import resource_index_backend as backend

    papers = paper_store.PaperStore(tmp_path / "papers")
    manifests = []
    for index in (1, 2):
        package = papers.items_root / "2026" / f"example-{index}"
        package.mkdir(parents=True)
        manifest = package / "manifest.json"
        manifests.append(manifest)
        paper_id = f"paper_{index:012d}"
        manifest.write_text(json.dumps({
            "paper_id": paper_id, "paper_key": paper_id, "title": f"Paper {index}",
            "source": {"created_at": 100, "updated_at": 200}, "files": {}, "relations": {},
        }), encoding="utf-8")
    monkeypatch.setattr(paper_store, "PAPER_STORE", papers)
    monkeypatch.setattr(refresh, "SOURCE_CHANGE_MARGIN_SECONDS", 0.0)
    types = (paper_index.PaperManifestAdapter, resource_index_knowledge.ProjectKnowledgeAdapter,
             resource_index_knowledge.SkillPackageAdapter)
    initial_adapters = [kind() for kind in types]
    store = backend.IndexStore()
    layer = refresh.AdapterLayer(store, initial_adapters, start_worker=False)
    try:
        for adapter in initial_adapters:
            layer.refresh_now(adapter.name)
        # First Knowledge discovery may materialize the installed project registry.
        # Establish the previous deployment's checkpoint after those writes settle.
        layer.refresh_now("project_knowledge")
        for adapter in initial_adapters:
            if saved_kind in ("legacy", "unknown"):
                state = store.adapter_source_state(adapter.name)
                legacy = resource_index_adapters.legacy_projection_fingerprint(adapter)
                assert legacy
                state["projection_code_fingerprint"] = (
                    "unknown-old-projection" if saved_kind == "unknown" and adapter.name == "paper"
                    else legacy
                )
                store.mark_checked(adapter.name, state)
    finally:
        layer.stop()

    if saved_kind == "offline-edit":
        changed = json.loads(manifests[0].read_text())
        changed["title"] = "Offline revision"
        manifests[0].write_text(json.dumps(changed))
    for index, module in enumerate((knowledge_source, skill_backend)):
        parser = tmp_path / f"parser-{index}.py"
        parser.write_text("# code changed between deployments\n")
        monkeypatch.setattr(module, "__file__", str(parser))

    reopened = backend.IndexStore()
    adapters = [kind() for kind in types]
    calls = []
    prior = {adapter.name: reopened.adapter_source_state(adapter.name) for adapter in adapters}
    for adapter in adapters:
        assert reopened.adapter_has_snapshot(adapter.name), (adapter.name, prior[adapter.name])
        if adapter.name == "project_knowledge":
            assert "sources_since" in prior[adapter.name], prior[adapter.name]
            assert prior[adapter.name]["registry_fingerprint"] == adapter._registry_fingerprint()
        original = adapter.scan

        def scan(name=adapter.name, original=original):
            calls.append(name)
            return original()

        monkeypatch.setattr(adapter, "scan", scan)
    paper = adapters[0]
    projected = []
    read_manifest = paper._record_for_manifest

    def record(path):
        projected.append(path)
        return read_manifest(path)

    monkeypatch.setattr(paper, "_record_for_manifest", record)
    layer = refresh.AdapterLayer(reopened, adapters, start_worker=False)
    try:
        for adapter in adapters:
            result = layer.refresh_now(adapter.name)
            state = reopened.adapter_source_state(adapter.name)
            assert state["projection_code_fingerprint"] == resource_index_adapters._adapter_projection_code_fingerprint(adapter)
            if adapter is paper and saved_kind == "offline-edit":
                assert result["incremental"] and result["upserted"] == 1
        # Legacy checkpoints predate Knowledge v2's multiline previews. Skill and
        # Paper still accept their v1 output, unless Paper's fingerprint is unknown.
        expected_scans = {
            "current": [],
            "legacy": ["project_knowledge"],
            "unknown": ["paper", "project_knowledge"],
            "offline-edit": [],
        }
        assert calls == expected_scans[saved_kind], {name: prior[name] for name in calls}
        if saved_kind == "offline-edit":
            assert projected == [manifests[0]]
        assert sorted(row["title"] for row in reopened.records_for_adapter("paper")) == (
            ["Offline revision", "Paper 2"] if saved_kind == "offline-edit" else ["Paper 1", "Paper 2"]
        )
    finally:
        layer.stop()

    # Reopening the upgraded checkpoint must not repeat either full scan.
    if saved_kind in ("legacy", "unknown"):
        calls.clear()
        next_layer = refresh.AdapterLayer(backend.IndexStore(), adapters, start_worker=False)
        try:
            for adapter in adapters:
                next_layer.refresh_now(adapter.name)
            assert calls == []
        finally:
            next_layer.stop()
