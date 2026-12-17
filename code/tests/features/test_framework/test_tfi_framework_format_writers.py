"""测试框架读写均使用 TFI 标签，保留有效业务内容。

:module: operations.test-framework
:risk: no-external-side-effects
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from management_portal.features.test_framework import live_adapter, runner_adapters, service, tau_campaign
from management_portal.features.test_framework.catalog_source import read_case_ids
from management_portal.features.test_framework.planner import RunPlanner
from management_portal.features.test_framework.records import RunCoordinator, RunRecords
from management_portal.features.test_framework.storage import case_state, save_case
from management_portal.features.test_framework.tau_residents import TauResidentAssignments
from management_portal.features.test_framework.tools import sync_catalog


RUN_ID = "testrun_0123456789abcdef"
CASE_ID = "test_0123456789ab"


def test_tfi_framework_format_writers_run_index_keeps_history(tmp_path):
    """读取历史摘要不产生运行索引文件。"""
    records = RunRecords(tmp_path)
    record = records.create({}, "fixture-user")
    assert RunRecords(tmp_path).recent_summaries()[0]["run_id"] == record["run_id"]
    assert not (tmp_path / "runs.json").exists()


def test_tfi_framework_format_writers_deletion_receipt(tmp_path):
    """删除结果标签切换但运行 ID、数量和警告语义保持。"""
    coordinator = RunCoordinator.__new__(RunCoordinator)
    def delete_many(ids, *, run_root):
        assert run_root == tmp_path
        return [{"run_id": item} for item in ids]
    coordinator.records = SimpleNamespace(delete_many=delete_many)
    coordinator.run_root = tmp_path
    with pytest.raises(PermissionError):
        coordinator.delete_reports([RUN_ID], "")
    assert coordinator.delete_reports([RUN_ID], "fixture-user") == {
        "schema": "tfi.test-run-deletion", "deleted_run_ids": [RUN_ID],
        "deleted_count": 1, "artifact_warnings": [],
    }


@pytest.mark.parametrize("method,tag", [
    ("query", "test-framework"), ("query_workspace", "test-workspace-catalog"),
    ("query_case_ids", "test-catalog-query"),
])
def test_tfi_framework_format_writers_catalog_responses(method, tag):
    """目录查询输出 TFI 标签并保留用例身份及投影。"""
    case_data = {"id": CASE_ID, "title": "fixture", "module": "operations.test-framework"}
    case = SimpleNamespace(**case_data, public=lambda: dict(case_data), workspace_summary=lambda: {"id": CASE_ID})
    instance = service.TestFrameworkService.__new__(service.TestFrameworkService)
    instance.catalog = SimpleNamespace(query=lambda _: [case], projection=lambda: ([case], []),
                                       summary=lambda _: {"fixture": True})
    instance.registry = SimpleNamespace(public=lambda: [{"id": "pytest", "available": True}])
    instance.tau_residents = SimpleNamespace(list=lambda _: [])
    result = getattr(instance, method)({})
    assert result["schema"] == f"tfi.{tag}"
    if method == "query_case_ids":
        assert result == {"schema": f"tfi.{tag}", "case_ids": [CASE_ID], "count": 1}
    else:
        assert result["cases"] == ([case_data] if method == "query" else [{"id": CASE_ID}])
        assert result["summary"] == {"fixture": True}
        assert result["recent_runs"] == [] and result["catalog_errors"] == []


def test_tfi_framework_format_writers_plan_identity():
    """预览格式切换不参与计划 ID 摘要，也不启动运行。"""
    planner = RunPlanner(SimpleNamespace(query=lambda _: []), SimpleNamespace())
    request = {"select": {"case_ids": [CASE_ID]}, "implementation": {"fail_fast": True}}
    original = deepcopy(request)
    result = planner.preview(request)
    assert result["schema"] == "tfi.test-run-plan"
    identity = {"selection": request["select"], "implementation": request["implementation"],
                "selected": [], "execution": {"mode": "batch", "groups": []}}
    expected = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
    assert result["plan_id"] == f"plan-{expected}"
    assert not result["executable"] and result["campaign"] == ""
    assert request == original


def test_tfi_framework_format_writers_report_keeps_usage_and_budget():
    """报告投影保留过程和产品问题，不创建 Campaign。"""
    record = {"run_id": RUN_ID, "status": "reported", "results": [{"status": "reported", "details": {
        "process": {"status": "blocked"},
        "issues": [{"category": "product", "severity": "blocking", "symptom": "保存后无法继续"}]}}],
              "groups": [], "plan": {"execution": {"mode": "parallel-modules", "max_parallel_modules": 3}}}
    original = deepcopy(record)
    result = tau_campaign.tau_report(record)
    assert result["schema"] == "tfi.portal-tau-report"
    assert result["status"] == "reported" and result["campaign_id"] == RUN_ID
    assert result["summary"]["reported"] == 1
    assert result["summary"]["process"]["blocked"] == 1
    assert result["summary"]["issues"]["product"] == 1
    assert result["execution"] == {"mode": "parallel-modules", "max_parallel_modules": 3,
                                   "account": "test-actor", "target": "not_recorded"}
    assert record == original


@pytest.mark.parametrize("deployments,expected", [
    (["release", "release"], "release"),
    (["dev"], "dev"),
    (["release", "dev"], "mixed"),
    ([""], "not_recorded"),
])
def test_tau_report_uses_observed_deployment(deployments, expected):
    """汇总采用原预检身份，缺失时不冒称 Dev，也不抹去不同部署。"""
    record = {"results": [{"details": {"target_preflight": {"deployment": value}}}
                          for value in deployments]}
    original = deepcopy(record)
    assert tau_campaign.tau_report(record)["execution"]["target"] == expected
    assert record == original


def test_tfi_framework_format_writers_assignment_preserves_existing_slots(tmp_path):
    """新增模块后原槽位保持，读写不产生映射文件。"""
    mapping = TauResidentAssignments(tmp_path)
    first = mapping.assignment("operations.test-framework")
    second = mapping.assignment("operations.test-workbench")
    assert first["slot_id"] != second["slot_id"]
    assert TauResidentAssignments(tmp_path).assignment(first["module_id"]) == first
    assert not (tmp_path / "tau-residents.json").exists()


def test_tfi_framework_format_writers_catalog_files(tmp_path, monkeypatch):
    """临时目录导出与 ID 写入切换标签，不改 ID 和定义正文。"""
    root = tmp_path / "source"
    (root / "tests/cases").mkdir(parents=True)
    ids = {"tests/cases/test_fixture.py::test_fixture": CASE_ID}
    sync_catalog.apply({"case_ids": ids, "orphan_live": []}, root)
    path = root / "tests/cases/case_ids.json"
    assert json.loads(path.read_text()) == {"schema": "tfi.test-case-ids", "ids": ids}
    before = path.read_bytes()
    assert read_case_ids(root) == ids and path.read_bytes() == before
    case = {"id": CASE_ID, "title": "unchanged definition"}
    monkeypatch.setattr(sync_catalog, "CatalogRepository", lambda **_: SimpleNamespace(
        projection=lambda: ([SimpleNamespace(public=lambda: dict(case))], [])))
    export = tmp_path / "catalog.json"
    assert sync_catalog.export(export, root) == 1
    assert json.loads(export.read_text()) == {"schema": "tfi.test-catalog", "cases": [case]}


def test_tfi_framework_format_writers_live_descriptor(tmp_path, monkeypatch):
    """Live 描述只换外层标签，演示摘要继续由原 Live 内容生成。"""
    live = {"mode": "sandbox", "target": "/fixture", "steps": [{"action": "inspect"}]}
    case = SimpleNamespace(id=CASE_ID, title="fixture", live=live)
    monkeypatch.setattr(live_adapter.api, "service", lambda: SimpleNamespace(catalog=SimpleNamespace(get=lambda _: case)))
    result = live_adapter.demo_descriptor(CASE_ID)
    assert result == {"schema": "tfi.portal-live-tour", "case_id": CASE_ID, "title": "fixture",
                      "revision": hashlib.sha256(json.dumps(live, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:24],
                      "demo": live}


@pytest.mark.parametrize("safe", [False, True])
def test_tfi_framework_format_writers_checkpoint(tmp_path, safe, monkeypatch):
    """执行原 checkpoint 写入，保留内层原句柄与清理状态。"""
    # Only the case run's writer: executing the case would verify live DEV
    # and invoke a Resident, outside this unit contract.
    case_run = runner_adapters._TauCaseRun.__new__(runner_adapters._TauCaseRun)
    case_run.run_dir = tmp_path
    handle = {"schema": "tfi.fixture-handle.v1", "resident_id": "resident_0123456789ab",
              "message_id": "msg_original", "idempotency_key": "original-key"}
    checks = []
    def terminal(resident_id, message_id):
        checks.append((resident_id, message_id))
        return True
    monkeypatch.setattr(runner_adapters, '_confirmed_terminal_input', terminal)
    original = deepcopy(handle)
    case_run.save_checkpoint(handle, safe=safe)
    assert case_state(tmp_path)["checkpoint"] == {"handle": handle, "safe_to_cleanup": safe}
    assert runner_adapters.TauAdapter.cleanup_ready(run_dir=tmp_path) is safe
    assert checks == ([(handle['resident_id'], handle['message_id'])] if safe else [])
    # Even a safe checkpoint cannot clean up a requeued/nonterminal input.
    monkeypatch.setattr(runner_adapters, '_confirmed_terminal_input', lambda *_: False)
    assert not runner_adapters.TauAdapter.cleanup_ready(run_dir=tmp_path)
    assert handle == original


def test_tfi_framework_format_writers_cleanup_receipt(tmp_path, monkeypatch):
    """规范 checkpoint 生成清理回执，不操作真实进程或团队。"""
    from management_portal.features.test_framework import tau_fixtures
    before = {"safe_to_cleanup": True, "handle": {"submission_state": "not_submitted",
              "resident_id": "original", "request_id": "request-original"}}
    monkeypatch.setattr(runner_adapters, "_terminate_artifact_helpers", lambda _: [])
    monkeypatch.setattr(runner_adapters, "_artifact_helper_targets", lambda _: set())
    monkeypatch.setattr(tau_fixtures, "cleanup", lambda _: {"complete": True, "fixture_only": True})
    adapter = runner_adapters.TauAdapter.__new__(runner_adapters.TauAdapter)
    for invalid in ({}, {"submission_state": "pending"}, None):
        save_case(tmp_path, checkpoint={"handle": invalid, "safe_to_cleanup": True})
        assert not adapter.cleanup_ready(run_dir=tmp_path)
        with pytest.raises(RuntimeError, match="尚未确认终止"):
            adapter.cleanup(run_dir=tmp_path, emit=lambda _: None)
        assert case_state(tmp_path)["checkpoint"]["handle"] == invalid
        assert not case_state(tmp_path)["cleanup"]
    save_case(tmp_path, checkpoint=before)
    receipt = adapter.cleanup(run_dir=tmp_path, emit=lambda _: None)
    assert receipt["schema"] == "tfi.portal-tau-helper-cleanup"
    assert receipt["complete"] and receipt["remaining_pids"] == receipt["terminated_pids"] == []
    assert case_state(tmp_path)["cleanup"] == receipt
    assert case_state(tmp_path)["checkpoint"] == before


def test_tfi_framework_format_writers_javascript():
    """Node 验证观察日志与 ISA 请求标签，不启动浏览器或连接服务。"""
    source = Path(__file__).resolve().parents[2] / "core/javascript/test_tfi_framework_format_writers.cjs"
    result = subprocess.run(["node", "--test", str(source)], capture_output=True, text=True, timeout=30)
    print(result.stdout)
    assert result.returncode == 0, result.stdout + result.stderr
