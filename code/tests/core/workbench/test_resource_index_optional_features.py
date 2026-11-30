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
    """功能适配器代码变化也使持久化索引投影指纹失效。

    :design: decision_8dc6b3d03ca7
    """
    from management_portal.features.article import resource_index as article_resource_index; from management_portal.features.paper import resource_index as paper_resource_index
    from management_portal.workbench.integration.resource_index_registries import ResourceRegistryAdapter

    module, adapter = (
        (article_resource_index, ResourceRegistryAdapter()) if feature == "article"
        else (paper_resource_index, paper_resource_index.PaperManifestAdapter())
    )
    before = adapter.fingerprint()
    monkeypatch.setattr(module, "PROJECTION_CODE_FINGERPRINT", "reloaded-code")
    assert adapter.fingerprint() != before


@pytest.mark.parametrize("adapter_name", ["paper", "paper_review"])
def test_paper_code_change_rebuilds_unchanged_sources(adapter_name, tmp_path, monkeypatch):
    """仅已加载的Paper投影代码变化，普通刷新也重建未变源文件的摘要。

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
    adapter = (paper_resource_index.PaperManifestAdapter() if adapter_name == "paper"
               else paper_resource_index.PaperReviewAdapter())
    store = backend.IndexStore()
    layer = resource_index_refresh.AdapterLayer(store, [adapter], start_worker=False)
    try:
        layer.refresh_now(adapter_name)
        assert [r["title"] for r in store.records_for_adapter(adapter_name)] == ["Original"]
        before = store.adapter_source_state(adapter_name)["projection_code_fingerprint"]
        # No source changes: simulate a reloaded adapter with a changed projection rule.
        monkeypatch.setattr(resource_index_refresh, "_find_source_changes", lambda _: {
            "changed": [], "missing": [], "resolved": {},
        })
        method = "_record_for_paper" if adapter_name == "paper" else "_record_for_review"
        original = getattr(adapter, method)
        monkeypatch.setattr(adapter, method, lambda *args: {**original(*args), "title": "Reprojected"})
        monkeypatch.setattr(paper_resource_index, "PROJECTION_CODE_FINGERPRINT", "reloaded-code", raising=False)
        layer.refresh_now(adapter_name)
        assert [r["title"] for r in store.records_for_adapter(adapter_name)] == ["Reprojected"]
        assert store.adapter_source_state(adapter_name)["projection_code_fingerprint"] != before
        assert layer.refresh_now(adapter_name)["changed"] is False
    finally:
        layer.stop()
