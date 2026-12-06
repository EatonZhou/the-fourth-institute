"""测试框架按当前结构读取，保留原始摘要、身份与写入格式。

:module: operations.test-framework
:risk: no-external-side-effects
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess

import pytest

from management_portal.features.test_framework.catalog import source_digests, planned_source_changed
from management_portal.features.test_framework.catalog_source import _explicit_cases, explicit_paths, read_case_ids
from management_portal.features.test_framework.models import CatalogError, Implementation
from management_portal.features.test_framework.records import RunRecords
from tests.support.instance_test_support import select_instance


READERS = (
    "test-run-index",
    "test-case-ids",
    "portal-design-live-cases",
    "portal-tau-cases",
    "portal-spec-design-cases",
)
CASE_ID = "test_0123456789ab"
RUN = {"run_id": "testrun_0123456789abcdef", "status": "failed",
       "summary": "original failure", "idempotency_key": "unchanged-key"}


def declaration(source):
    return {
        "id": CASE_ID, "key": "format-reader", "title": "Local declaration",
        "module": "operations.test-framework", "importance": "P2", "aspects": ["functional"],
        "is_design_point": True, "design_refs": ["decision_format_fixture"],
        "design_point_ref": "decision_format_fixture#reader",
        "live": {"mode": "sandbox", "target": "/", "steps": [{"action": "inspect"}]},
        "implementations": [{"id": "impl-format-reader", "runner": "tau",
            "entrypoint": "fixture:format-reader", "source": source, "profiles": [],
            "risk": "no-external-side-effects", "task_prompt": "Do not execute this fixture.",
            "line": 12}],
    }


@pytest.fixture(params=READERS)
def reader(request, tmp_path):
    tag = request.param
    if tag == "test-run-index":
        path = tmp_path / "run-index.json"
        document = {"runs": [deepcopy(RUN)]}
        read = RunRecords(path)._read_index
        expected = [RUN]
    elif tag == "test-case-ids":
        path = tmp_path / "tests/cases/case_ids.json"
        expected = {"tests/cases/test_fixture.py::test_read": CASE_ID}
        document = {"ids": expected.copy()}
        read = lambda: read_case_ids(tmp_path)
    else:
        filename = {"portal-design-live-cases": "design_live/format.json",
                    "portal-tau-cases": "tau_cases.json",
                    "portal-spec-design-cases": "spec_design_cases.json"}[tag]
        path = tmp_path / "tests/cases" / filename
        source = path.relative_to(tmp_path).as_posix()
        case = declaration(source)
        document = {"cases": [case]}
        if tag == "portal-design-live-cases":
            read = lambda: _explicit_cases(explicit_paths(tmp_path))
            expected = [case]
        else:
            implementation = Implementation.parse(case["implementations"][0], CASE_ID).public()
            def read():
                # Catalog loading and source fingerprinting share the source classification.
                _explicit_cases(explicit_paths(tmp_path))
                return source_digests(CASE_ID, implementation, tmp_path)
            expected = implementation
    path.parent.mkdir(parents=True, exist_ok=True)
    document.update(schema=f"tfi.{tag}.v1", summary="原文", identity="fixture-only")
    return tag, path, document, read, expected


def write_document(path, document):
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path.read_bytes()


@pytest.mark.parametrize("label", [{}, {"schema": "different-format-label"}])
def test_framework_reads_current_fields_without_rewriting(reader, tmp_path, label):
    """按结构读取，保留原始文件、用例身份与摘要。"""
    tag, path, document, read, expected = reader
    document.pop("schema")
    document.update(label)
    original = write_document(path, document)
    result = read()
    assert path.read_bytes() == original
    if tag in {"portal-tau-cases", "portal-spec-design-cases"}:
        snapshot = deepcopy(document)
        del snapshot["cases"][0]["implementations"][0]["line"]
        encoded = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        assert result == {"source_sha256": hashlib.sha256(original).hexdigest(),
                          "source_case_sha256": hashlib.sha256(encoded).hexdigest()}
        plan = {"case_id": CASE_ID, "implementation": expected, **result}
        assert not planned_source_changed(plan, tmp_path)
        document["cases"][0]["implementations"][0]["task_prompt"] += " Changed."
        write_document(path, document)
        assert planned_source_changed(plan, tmp_path)
    else:
        assert result == expected


def test_framework_keeps_non_schema_validation(reader):
    """规范标签不放宽运行列表、Live 前提或实现身份验证。"""
    tag, path, document, read, _ = reader
    document["schema"] = f"tfi.{tag}.v1"
    if tag == "test-run-index":
        document["runs"] = {}
    elif tag == "test-case-ids":
        document["ids"] = 42
    elif tag == "portal-design-live-cases":
        document["cases"][0].pop("live")
    else:
        document["cases"][0]["implementations"][0]["id"] = "different-implementation"
    original = write_document(path, document)
    error = {"test-run-index": RuntimeError}.get(tag, CatalogError)
    with pytest.raises(error):
        read()
    assert path.read_bytes() == original


def test_tau_source_classification_uses_repository_owned_location(tmp_path):
    path = tmp_path / "other" / "tau_cases.json"
    path.parent.mkdir()
    source = path.relative_to(tmp_path).as_posix()
    case = declaration(source)
    write_document(path, {"schema": "tfi.portal-tau-cases.v1", "cases": [case]})
    implementation = Implementation.parse(case["implementations"][0], CASE_ID).public()
    with pytest.raises(CatalogError):
        source_digests(CASE_ID, implementation, tmp_path)


def test_run_index_writer_still_emits_legacy_format(tmp_path):
    """测试运行索引写入规范 tfi.test-run-index 标签，读回原运行记录且读取不改写文件。"""
    path = tmp_path / "index.json"
    records = RunRecords(path)
    records._write_index([deepcopy(RUN)])
    original = path.read_bytes()
    assert json.loads(original) == {"schema": "tfi.test-run-index", "runs": [RUN]}
    assert records._read_index() == [RUN]
    assert path.read_bytes() == original


def test_tfi_framework_javascript_deployment_reader():
    """Dev 目标解析用真实 Node 读取临时注册文件，不启动浏览器。"""
    source = Path(__file__).resolve().parents[2] / "core/javascript/test_tfi_framework_format.cjs"
    result = subprocess.run(["node", "--test", str(source)], capture_output=True, text=True, timeout=30)
    print(result.stdout)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.fixture(autouse=True)
def deleted_reader_settings_do_not_enable_aliases(tmp_path, monkeypatch):
    root = select_instance(monkeypatch, tmp_path / "instance", site={"deployment": {"compatibility": {
        "format_namespaces": ["archive."],
        "domain_values": {"test_framework.schema_aliases": {
            f"tfi.{tag}.v1": [f"archive.{tag}.v1"] for tag in READERS}},
    }}}).root
    site = root / "site.json"
    before = site.read_bytes()
    yield
    assert site.read_bytes() == before
