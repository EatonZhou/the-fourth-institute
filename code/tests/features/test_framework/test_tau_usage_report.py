"""TAU reports use; missing observations never become a product verdict.

:module: workflow.repository
"""
import json
import os
import pytest

from management_portal.features.test_framework.tau import parse_result
from management_portal.features.test_framework.records import TERMINAL, aggregate_status, failure_class


def test_report_can_finish_with_blocked_process_and_no_timing_or_screenshot():
    report = {
        "summary": "保存后不能继续编辑",
        "process": {"status": "blocked", "steps": ["创建", "保存"],
                    "stopped_at": "编辑", "reason": "编辑器未恢复"},
        "issues": [{"category": "product", "severity": "blocking", "step": "编辑",
                    "symptom": "刷新后仍不能编辑", "evidence": []}],
        "performance": [], "evidence": [], "evidence_gaps": ["截图未记录", "耗时未记录"],
    }
    result = parse_result("PORTAL_TAU_RESULT: " + json.dumps(report))
    assert result["status"] == "reported"
    assert result["process"] == report["process"]
    assert result["issues"] == report["issues"]
    assert result["evidence_gaps"] == report["evidence_gaps"]


def test_report_keeps_case_tool_and_execution_notes_separate_from_product():
    issues = [{"category": category, "severity": "minor", "step": "准备",
               "symptom": category, "evidence": []}
              for category in ("case", "tool", "execution")]
    result = parse_result("PORTAL_TAU_RESULT: " + json.dumps({
        "process": {"status": "completed"}, "issues": issues,
        "performance": [{"step": "打开", "duration_ms": None, "observation": "未记录"}],
    }))
    assert result["status"] == "reported"
    assert result["issues"] == issues
    assert result["performance"][0]["duration_ms"] is None


def test_report_is_terminal_without_changing_pytest_verdicts():
    assert "reported" in TERMINAL
    assert aggregate_status(["reported", "reported"]) == "reported"
    assert failure_class("reported", None, {}) == ""
    assert aggregate_status(["passed", "failed"]) == "failed"
    assert aggregate_status(["passed"]) == "passed"


def test_missing_material_is_recorded_without_changing_process_or_issues(tmp_path):
    from management_portal.features.test_framework.runner_adapters import _TauCaseRun

    execution = object.__new__(_TauCaseRun)
    execution.run_dir = tmp_path
    execution.run_id = 'testrun_local'
    execution.planned = {'case_id': 'test_local'}
    (tmp_path / "notes.json").write_text("{}")
    report = {"status": "reported", "process": {"status": "completed"},
              "issues": [], "evidence": ["missing.png", "notes.json", "../outside", "bad\u0000path"]}
    execution._record_material_gaps(report)
    assert report["status"] == "reported"
    assert report["issues"] == []
    assert report["evidence"] == ["notes.json"]
    assert len(report["evidence_gaps"]) == 3


def test_material_references_resolve_only_in_the_reporting_case(tmp_path):
    from management_portal.features.test_framework.runner_adapters import _TauCaseRun

    run = 'testrun_cb90f89a3583fa32'
    module = 'module-resident.conversation'
    case = 'test_94b17916d4ba'
    prefix = f'{run}/{module}/{case}'
    execution = object.__new__(_TauCaseRun)
    execution.run_dir = tmp_path / prefix
    execution.run_id = run
    execution.planned = {'case_id': case}
    (execution.run_dir / 'details').mkdir(parents=True)
    (execution.run_dir / 'run-context.json').write_text('{}')
    (execution.run_dir / 'details' / 'trace.txt').write_text('observed')
    other = f'{run}/{module}/test_d5ec8734bc10/run-context.json'
    # A sibling file and an identically named local copy cannot back another case's citation.
    for root in (tmp_path, execution.run_dir):
        sibling = root / other
        sibling.parent.mkdir(parents=True)
        sibling.write_text('{}')
    invalid = [prefix, f'{prefix}/details', f'{prefix}/missing.json', other,
               f'testrun_other/{module}/{case}/run-context.json',
               f'{run}/module-other/{case}/run-context.json',
               f'{prefix}/../test_d5ec8734bc10/run-context.json']
    if os.name == 'posix':
        (execution.run_dir / 'linked.json').symlink_to(tmp_path / other)
        invalid.append(f'{prefix}/linked.json')
    report = {'evidence': [f'{prefix}/run-context.json', f'{prefix}/details/trace.txt', *invalid],
              'evidence_gaps': ['未采样']}
    execution._record_material_gaps(report)
    assert report['evidence'] == ['run-context.json', 'details/trace.txt']
    assert report['evidence_gaps'] == ['未采样', *[f'材料未记录或不可读取：{item}' for item in invalid]]


def test_uncited_material_remains_available_for_usage_report(tmp_path):
    from management_portal.features.test_framework.runner_adapters import TauAdapter

    adapter = object.__new__(TauAdapter)
    (tmp_path / "observation.json").write_text("{}")
    adapter.retain_observations(run_dir=tmp_path, details={"evidence": []})
    assert (tmp_path / "observation.json").exists()


def test_interrupted_run_gets_three_part_report_without_product_claim():
    from management_portal.features.test_framework.tau_usage_report import interrupted_report, report_counts

    details = interrupted_report("error", {"summary": "执行器断开", "issues": ["没有收到结构化报告"]})
    assert details["process"]["status"] == "blocked"
    assert details["issues"][0]["category"] == "tool"
    assert details["performance"] == []
    assert details["evidence_gaps"]
    waiting = interrupted_report("unsupported", {"summary": "浏览器不可用"})
    assert waiting["process"]["status"] == "not_started"
    counts = report_counts([{"status": "error", "details": details}, {"status": "unsupported", "details": waiting}])
    assert counts["reported"] == 2
    assert counts["issues"]["product"] == 0


def test_single_observations_are_normalized_to_lists():
    from management_portal.features.test_framework.tau_usage_report import usage_report

    report = usage_report({"process": {"status": "completed", "steps": "打开"},
                          "performance": {"step": "打开", "duration_ms": 120},
                          "evidence": "screen.png", "evidence_gaps": "截图时间未记录",
                          "issues": {"category": "case", "severity": "minor", "symptom": "步骤已修正", "evidence": "notes.txt"}})
    assert report["process"]["steps"] == ["打开"]
    assert report["performance"] == [{"step": "打开", "duration_ms": 120}]
    assert report["evidence"] == ["screen.png"]
    assert report["issues"][0]["step"] == "未记录"
    assert report["issues"][0]["evidence"] == ["notes.txt"]


@pytest.mark.parametrize("field,value", [("status", []), ("category", {}), ("severity", [])])
def test_malformed_enumerations_raise_a_report_format_error(field, value):
    from management_portal.features.test_framework.tau_usage_report import usage_report

    payload = {"process": {"status": "completed"}, "issues": [
        {"category": "tool", "severity": "minor", "symptom": "观察"}]}
    (payload["process"] if field == "status" else payload["issues"][0])[field] = value
    with pytest.raises(ValueError):
        usage_report(payload)


def test_cleanup_error_is_a_tool_issue_without_rewriting_user_process():
    from management_portal.features.test_framework.tau_usage_report import interrupted_report, report_counts

    original = {"process": {"status": "completed", "steps": ["创建", "编辑"]}, "issues": [],
                "performance": [{"step": "创建", "duration_ms": 123}], "cleanup_error": "helper did not exit"}
    report = interrupted_report("error", original)
    assert report["process"] == original["process"]
    assert report["performance"] == original["performance"]
    assert report["issues"] == [{"category": "tool", "severity": "blocking", "step": "框架清理",
                                 "symptom": "helper did not exit", "evidence": []}]
    assert report_counts([{"details": report}])["issues"]["tool"] == 1
    assert interrupted_report("error", report)["issues"] == report["issues"]


def test_running_campaign_summary_counts_completed_reports_before_final_report(tmp_path, monkeypatch):
    from management_portal.features.test_framework import records as module
    records = module.RunRecords(tmp_path / 'runs.json')
    run = records.create({'campaign': 'tau', 'selected': [], 'execution': {'groups': []}}, 'sample_admin')
    records.update(run['run_id'], {'status': 'running'})
    result = {'case_id': 'test_aaaaaaaaaaaa', 'status': 'reported', 'details': {
        'process': {'status': 'completed'}, 'issues': [
            {'category': 'product', 'severity': 'impact', 'symptom': 'draft lost'},
            {'category': 'tool', 'severity': 'minor', 'symptom': 'helper recovered'}]}}
    records.append_result(run['run_id'], '', result)
    summary = records.recent_summaries()[0]['usage_summary']
    assert summary['reported'] == 1
    assert summary['issues']['product'] == 1
    assert summary['issues']['tool'] == 1
    monkeypatch.setattr(module, '_executor_alive', lambda _: True)
    coordinator = module.RunCoordinator(records, tmp_path / 'artifacts', launch=lambda _: None)
    detail = coordinator.get(run['run_id'], 'sample_admin')
    assert detail['status'] == 'running'
    assert detail['report'] == {}
    assert detail['usage_summary'] == summary
