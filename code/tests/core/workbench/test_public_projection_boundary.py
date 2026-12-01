"""公共发行保留内置工作台和 Lenia 示例，项目专属应用由各自站点维护。

:module: operations.deployment
:profiles: local.fixture
:risk: no-external-side-effects
"""
import json
import os
from pathlib import Path


CODE = Path(__file__).resolve().parents[3]
PRIVATE_DIRECTORY = "research_apps"
PRIVATE_PACKAGE = "portal-research-projections"
PRIVATE_PYTEST = "test_research_projection.py"
PRIVATE_MIXED_TEST = "::test_research_outputs_preserve_historical_source_and_revision"
PRIVATE_NAVIGATION_STEP = "只读打开当前可用语义优化工作台"


def test_public_source_excludes_the_private_research_package():
    """公共源码不携带项目投影的可执行包、冻结输入或专属测试。"""
    examples = CODE / "examples/lineage_projections"
    assert sorted(path.name for path in examples.iterdir()) == ["lenia"]
    assert (examples / "lenia/package.json").is_file()

    workbench = CODE / "management_portal/workbench"
    assert not (workbench / PRIVATE_DIRECTORY).exists()
    assert not (CODE / "tests/core" / PRIVATE_PYTEST).exists()
    assert not (CODE / "tests/cases/research_projection_contract.md").exists()
    for directory, children, files in os.walk(workbench):
        children[:] = [name for name in children if name not in {"node_modules", "dist", "__pycache__"}]
        if "package.json" in files:
            package = Path(directory) / "package.json"
            assert json.loads(package.read_text(encoding="utf-8")).get("name") != PRIVATE_PACKAGE, package


def test_public_catalog_does_not_select_private_projection_sources():
    """公共用例目录保留宿主导航和内置工作台的测试，且不指向项目专属输入。"""
    case_root = CODE / "tests/cases"
    pins = json.loads((case_root / "case_ids.json").read_text(encoding="utf-8"))["ids"]
    assert not any(
        PRIVATE_PYTEST in node or node.endswith(PRIVATE_MIXED_TEST)
        or PRIVATE_DIRECTORY in Path(node.split("::", 1)[0]).parts
        for node in pins
    )
    assert "tests/core/test_development_projection_javascript.py::test_node_contracts" in pins
    assert "tests/core/test_lenia_http.py::test_lenia_http_hashing_and_published_artifacts" in pins

    cases = [
        case
        for path in (case_root / "tau_cases.json", case_root / "spec_design_cases.json",
                     *sorted((case_root / "design_live").glob("*.json")))
        for case in json.loads(path.read_text(encoding="utf-8"))["cases"]
    ]
    for case in cases:
        for implementation in case["implementations"]:
            entry = implementation["entrypoint"]
            source = implementation.get("source", "")
            assert PRIVATE_PYTEST not in entry and PRIVATE_PYTEST not in source, case["id"]
            assert not entry.endswith(PRIVATE_MIXED_TEST), case["id"]
            assert PRIVATE_DIRECTORY not in Path(source).parts, case["id"]
            assert PRIVATE_DIRECTORY not in Path(entry.split("::", 1)[0]).parts, case["id"]
            assert PRIVATE_NAVIGATION_STEP not in implementation.get("task_prompt", ""), case["id"]
    keys = {case["key"] for case in cases}
    assert "tau.projection.portal-development-feedback-loop" in keys
    assert "tau.projection.custom-projection-navigation" in keys
