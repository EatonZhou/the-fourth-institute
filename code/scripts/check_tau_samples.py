#!/usr/bin/env python3
"""Run the fixed, isolated TAU prompt/helper examples; never start a Campaign."""
from pathlib import Path
import hashlib
import os
import subprocess
import sys
import tempfile
import time
from xml.etree import ElementTree


# f5ab3af1 removed the retired account-gate sample; it has no live node.
SAMPLES = (
    "tests/features/test_framework/test_tau_usage_report.py",
    "tests/features/test_framework/test_tau_fixture_native_ownership.py",
    "tests/features/test_framework/test_tau_fixture_prerequisites.py",
    "tests/features/test_framework/test_tau_runtime.py::test_tau_prompt_carries_the_campaign_resident_runtime",
    "tests/features/test_framework/test_tau_runtime.py::test_tau_checks_actual_business_binding_before_dispatch",
    "tests/features/test_framework/test_tfi_framework_format_writers.py::test_tfi_framework_format_writers_report_keeps_usage_and_budget",
    "tests/features/test_framework/test_tfi_framework_format_writers.py::test_tau_report_uses_observed_deployment",
    "tests/core/resources/test_tau_review_evidence.py",
    "tests/core/test_tau_route_limit_evidence.py",
    "tests/core/test_tau_editor_evidence.py",
    "tests/core/test_tau_editor_response_deadline.py",
    "tests/features/test_framework/test_tau_evidence_readiness.py::test_network_review_separates_refusal_from_unproven_cancellation",
    "tests/core/test_watchboard_action_contract.py::test_tau_finite_instruction_evidence_keeps_the_original_response",
    "tests/core/test_tau_evidence_api.py",
    "tests/core/test_tau_workspace_root_read.py",
    "tests/features/test_framework/test_tau_browser_bootstrap.py::test_instruction_helper_failures_keep_original_safe_target_scope",
    "tests/core/test_tau_observer_request_contract.py::test_native_resource_instruction_failures_retain_safe_target_scope",
    "tests/core/resources/test_tau_chat_ready_evidence.py",
    "tests/core/test_tau_readiness_samples.py",
    "tests/core/test_tau_home_chat_navigation.py",
    "tests/core/test_tau_session_dom_evidence.py::test_session_prerequisites_read_native_identity_search_and_node_captures",
    "tests/core/test_tau_hatg_fork_evidence.py",
    "tests/features/test_framework/test_tau_browser_bootstrap.py::test_template_account_preflight_checks_steward_before_apply",
    "tests/features/test_framework/test_tau_browser_bootstrap.py::test_region_wait_follows_replaced_dom_and_requires_settled_attribute",
    "tests/features/test_framework/test_tau_browser_bootstrap.py::test_trigger_path_wait_observes_original_path_after_input_completion",
    "tests/features/test_framework/test_tau_browser_bootstrap.py::test_terminal_wait_retains_transient_reads_and_original_deadline",
    "tests/features/test_framework/test_tau_browser_bootstrap.py::test_prompt_first_refresh_waits_for_the_original_view_to_remount",
    "tests/core/society_service/test_family_lifecycle_elements.py::test_tau_fixture_isolation_preserves_existing_family_policy_and_members",
    "tests/core/society_service/test_family_lifecycle_elements.py::test_tau_creation_records_family_wire_before_fixture_isolation",
    "tests/core/society_service/test_family_account_priority.py::test_family_updates_expose_no_account_switch_policy",
    "tests/core/society_service/test_family_template_sync.py::test_a_family_built_by_an_older_template_is_regenerated_once",
    "tests/core/test_hatg_arrange_viewport.py::test_hatg_effect_diagnostics_and_script_remain_readable",
    "tests/features/test_framework/test_tau_browser_bootstrap.py::test_the_bootstrap_waits_for_a_running_tool_in_the_live_chat_card[summary]",
    "tests/features/test_framework/test_tau_browser_bootstrap.py::test_the_bootstrap_waits_for_a_running_tool_in_the_live_chat_card[reloaded_detail]",
    "tests/features/test_framework/test_tau_browser_bootstrap.py::test_the_bootstrap_waits_for_a_running_tool_in_the_live_chat_card[completed_only]",
)


def main():
    code = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env.pop("PORTAL_DEPLOYMENT", None)
    env["PYTHONPATH"] = str(code)
    env["TFI_TEST_PYTHON"] = sys.executable
    # Repository test fixtures select their disposable database and runtime.
    framework = code / "management_portal/features/test_framework"
    def sources():
        paths = [framework / "config/tau_runner_prompt.md", framework / "tau.py",
                 framework / "workflows.py", framework / "tau_campaign.py", framework / "tau_fixtures.py",
                 framework / "tau_fixture_paths.py",
                 framework / "tau_fixture_access.py", framework / "tau_execution_prerequisites.py",
                 framework / "tau_workspace_fixture.py",
                 framework / "tau_runtime.py",
                 *sorted(framework.glob("tau*.js"))]
        return {str(p.relative_to(code)): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    before = sources()
    print("TAU fixed samples: native UI + isolated ISA; no model or production mutation", flush=True)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="tau-fixed-samples-") as temporary:
        report = Path(temporary) / "results.xml"
        command = [sys.executable, "-m", "pytest", "-q", "-ra", "--junitxml=" + str(report),
                   *SAMPLES]
        try:
            result = subprocess.run(command, cwd=code, env=env, check=False, timeout=300)
        except subprocess.TimeoutExpired:
            print("FAIL: fixed samples exceeded five minutes", flush=True)
            return 1
        if result.returncode:
            return result.returncode
        if not report.is_file() or list(ElementTree.parse(report).iter("skipped")):
            print("FAIL: every fixed sample must run; missing results or skips are not a pass", flush=True)
            return 1
    if sources() != before:
        print("FAIL: prompt/helpers changed during the sample run", flush=True)
        return 1
    print(f"PASS: {len(SAMPLES)} fixed selections, {time.monotonic() - started:.2f}s; "
          f"prompt sha256={before['management_portal/features/test_framework/config/tau_runner_prompt.md']}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
