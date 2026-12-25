"""Provider onboarding keeps installation, authorization and execution separate.

:module: execution.providers
"""
from types import SimpleNamespace
from unittest.mock import Mock
import json
import os
import sys

import pytest

from management_portal.execution.providers import account_probes
from management_portal.execution.accounts import setup as setup, registrations as registrations
from management_portal.execution.providers import updates as updates
from management_portal.hatg.contracts import InstructionError


def invoke(**args):
    return SimpleNamespace(caller="alice", argument=args.get)


def row(provider="claude"):
    return {"account_id": "existing", "provider": provider, "kind": "subscription_login",
            "route_id": "existing", "config": {}, "version": 1, "enabled": True}


@pytest.mark.parametrize("provider", ["codex", "claude", "kimi", "dsh", "opencode"])
def test_prepare_reuses_existing_runtime(monkeypatch, provider):
    """已有运行时不下载安装、不要求隔离路径。"""
    runtime = Mock()
    monkeypatch.setattr(updates, "runtimes", lambda: {provider: runtime})
    monkeypatch.setattr(updates, "runtime_available", lambda name: True)
    assert updates.prepare_runtime(provider) == {"status": "ready", "source": "existing"}
    runtime.stage.assert_not_called()


def test_prepare_api_needs_no_program():
    assert updates.prepare_runtime("provider_api")["source"] == "not_required"


@pytest.mark.parametrize("provider", ["codex", "claude"])
def test_login_reuses_path_or_prepared_runtime(monkeypatch, tmp_path, provider):
    from management_common.site import config as site_config
    from management_portal.execution.accounts import login as account_login
    monkeypatch.setattr(site_config, "read_site_config", lambda: {})
    runtime = updates.CodexRuntime if provider == "codex" else updates.ClaudeRuntime
    binary = tmp_path / ("codex" if provider == "codex" else
                        "lib/python3.12/site-packages/claude_agent_sdk/_bundled/claude")
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.write_text("#!/bin/sh\nexit 0\n")
    binary.chmod(0o755)
    monkeypatch.setattr(runtime, "link", lambda self: binary if provider == "codex" else tmp_path)
    monkeypatch.setattr(account_login.shutil, "which", lambda _: None)
    assert account_login.login_command(provider, status=True)[0] == str(binary)
    existing = str(tmp_path / "developer-installed-cli")
    monkeypatch.setattr(account_login.shutil, "which", lambda _: existing)
    # Codex logs in with its runtime link, which itself reuses PATH.
    assert account_login.login_command(provider)[0] == (str(binary) if provider == "codex" else existing)


def test_codex_link_is_owned_by_the_selected_code(monkeypatch, tmp_path):
    managed = tmp_path / 'code/dependencies/providers/codex'
    monkeypatch.setattr(updates, 'provider_entry', lambda key: managed)
    monkeypatch.setattr(updates.shutil, 'which', lambda _: str(tmp_path / 'foreign-codex'))
    assert updates.CodexRuntime().link() == managed


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX executables and directory permissions")
def test_a_broken_codex_on_path_is_left_alone_while_portal_prepares_its_own(monkeypatch, tmp_path):
    """PATH 上无法运行的 Codex 保持原样，准备运行环境改用 Portal 自己的运行时

    之后后台和登录都使用 Portal 准备的 Codex。
    """
    from management_common.site import config as site_config
    from management_common.tasks import business_tasks
    from management_portal.execution.accounts import login as account_login; from management_portal.execution.providers import candidate as provider_candidate
    monkeypatch.setattr(site_config, "read_site_config", lambda: {})
    monkeypatch.setattr(updates, "RUNTIMES", tmp_path / "runtimes")
    monkeypatch.setattr(updates, "provider_entry", lambda key: updates.RUNTIMES / "codex")
    monkeypatch.setattr(updates, "STATE_ROOT", tmp_path / "state")
    system = tmp_path / "system-bin"
    system.mkdir()
    broken = system / "codex"
    broken.write_text("#!/bin/sh\necho 'Missing optional dependency' >&2\nexit 1\n")
    broken.chmod(0o755)
    monkeypatch.setenv("PATH", str(system) + os.pathsep + os.environ["PATH"])

    def stage(self, versions):
        root = updates.RUNTIMES / f"codex-cli-{versions[0]}"
        binary = self.link_target(root)
        binary.parent.mkdir(parents=True)
        binary.write_text(f"#!/bin/sh\necho 'codex-cli {versions[0]}'\n")
        binary.chmod(0o755)
        return root

    monkeypatch.setattr(updates.CodexRuntime, "available", lambda self: ("1.2.3",))
    monkeypatch.setattr(updates.CodexRuntime, "stage", stage)
    validated = []
    monkeypatch.setattr(provider_candidate, "validate",
                        lambda provider, root, active: validated.append((provider, root, active)))
    monkeypatch.setattr(updates.CodexRuntime, "services", property(lambda self: ()))
    monkeypatch.setattr(updates, "runtimes", lambda: {"codex": updates.CodexRuntime()})
    monkeypatch.setattr(updates, "_active_executions", lambda provider: 0)
    monkeypatch.setattr(business_tasks, "start", lambda task_id, work: work())
    assert updates.CodexRuntime().link() == updates.RUNTIMES / "codex"
    assert not updates.runtime_available("codex")
    system.chmod(0o555)  # like a system directory the service user cannot write
    try:
        updates.prepare_runtime("codex")
    finally:
        system.chmod(0o755)
    receipt = updates.preparation_status("codex")
    assert receipt["status"] == "ready", receipt
    managed = updates.RUNTIMES / "codex"
    assert validated == [("codex", updates.RUNTIMES / "codex-cli-1.2.3", managed)]
    assert managed.resolve() == updates.CodexRuntime().link_target(updates.RUNTIMES / "codex-cli-1.2.3")
    assert updates.CodexRuntime().link() == managed
    assert account_login.provider_binary("codex") == str(managed)
    assert [path.name for path in system.iterdir()] == ["codex"]
    assert "Missing optional dependency" in broken.read_text()


def test_preparation_publishes_phase_before_blocking_work(monkeypatch, tmp_path):
    from management_common.tasks import business_tasks
    observed = []

    def observe(expected):
        state = json.loads((tmp_path / "provider-updates.json").read_text())
        progress = state["preparations"]["claude"]
        assert progress["status"] == "preparing"
        assert progress["phase"] == expected
        assert progress["started_at"] <= progress["updated_at"]
        observed.append(expected)

    runtime = Mock()
    runtime.prepare_prerequisites.side_effect = lambda: observe("prerequisites")
    runtime.available.side_effect = lambda: observe("download") or {}
    runtime.stage.side_effect = lambda versions: observe("dependency_install") or tmp_path / "runtime"
    monkeypatch.setattr(updates, "STATE_ROOT", tmp_path)
    monkeypatch.setattr(updates, "runtimes", lambda: {"claude": runtime})
    monkeypatch.setattr(updates, "_runtime_installed", lambda runtime: False)
    monkeypatch.setattr(updates, "runtime_available", lambda name: False)
    monkeypatch.setattr(updates, "_activate", lambda *args, **kwargs: observe("service_activation") or True)
    monkeypatch.setattr(business_tasks, "start", Mock(side_effect=AssertionError("Script owns the preparation")))
    preparation = updates.prepare_runtime("claude", background=False)
    assert preparation["status"] == "ready" and "owner" not in preparation
    assert observed == ["prerequisites", "download", "dependency_install", "service_activation"]
    result = json.loads((tmp_path / "provider-updates.json").read_text())["preparations"]["claude"]
    assert result["status"] == "ready" and "phase" not in result


def test_missing_runtime_preparation_can_retry(monkeypatch, tmp_path, caplog):
    from management_common.tasks import business_tasks
    runtime = Mock()
    runtime.stage.side_effect = [RuntimeError("private download details"), tmp_path / "runtime"]
    monkeypatch.setattr(updates, "STATE_ROOT", tmp_path)
    monkeypatch.setattr(updates, "runtimes", lambda: {"claude": runtime})
    installed = []
    monkeypatch.setattr(updates, "_runtime_installed", lambda runtime: bool(installed))
    monkeypatch.setattr(updates, "runtime_available", lambda name: bool(installed))
    monkeypatch.setattr(updates, "_activate", lambda *args, **kwargs: installed.append(True) or True)
    monkeypatch.setattr(business_tasks, "start", lambda task_id, work: work())
    updates.prepare_runtime("claude")
    failed = updates.preparation_status("claude")
    assert failed["status"] == "failed" and "private" not in str(failed)
    assert "claude preparation failed at dependency_install" in caplog.text and "private" not in caplog.text
    updates.prepare_runtime("claude")
    assert updates.preparation_status("claude")["status"] == "ready"


@pytest.mark.parametrize("previous", ["pending", "failed", "preparing"])
def test_preparation_observes_recovered_runtime(monkeypatch, tmp_path, previous):
    monkeypatch.setattr(updates, "STATE_ROOT", tmp_path)
    monkeypatch.setattr(updates, "runtime_available", lambda _: True)
    (tmp_path / "provider-updates.json").write_text(json.dumps({"preparations": {
        "claude": {"status": previous, "message": "old failure or waiting message"}}}))
    result = updates.preparation_status("claude")
    assert result["status"] == "ready"
    assert not result.get("message")


def test_preparation_does_not_claim_a_removed_runtime_is_ready(monkeypatch, tmp_path):
    monkeypatch.setattr(updates, "STATE_ROOT", tmp_path)
    monkeypatch.setattr(updates, "runtime_available", lambda _: False)
    (tmp_path / "provider-updates.json").write_text(json.dumps({"preparations": {
        "claude": {"status": "ready", "source": "installed"}}}))
    assert updates.preparation_status("claude")["status"] == "missing"


@pytest.mark.parametrize("provider", ["codex", "claude", "provider_api"])
def test_check_uses_normal_execution_owner(monkeypatch, tmp_path, provider):
    from management_portal.execution.resident import configuration as resident_configuration; from management_portal.execution.accounts import hosting as account_hosting
    hosting = []
    monkeypatch.setattr(account_hosting, "start_codex_instance", lambda account_id: hosting.append(account_id))
    account = row(provider)
    monkeypatch.setattr(setup, "catalog", lambda _row: {"models": ["model"]})
    if provider == "provider_api":
        account.update(kind="api_profile", config={"api_id": "api_existing"})
        from management_portal.execution.providers.ai_provider_registry import shared_ai_provider_registry
        monkeypatch.setattr(shared_ai_provider_registry, "get", lambda _: {"kind": "openai"})
    if provider == "claude":
        from management_portal.execution.providers import service_units as portal_service_units
        monkeypatch.setattr(portal_service_units, "start_claude_service", lambda: None)
        monkeypatch.setattr(account_probes, "_started_claude_catalog", lambda row, catalog: {"models": ["model"]})
    monkeypatch.setattr(setup, "account", lambda _: account)
    monkeypatch.setattr(setup, "signature", lambda _: {"registration_version": 1})
    monkeypatch.setattr(updates, "STATE_ROOT", tmp_path)
    monkeypatch.setattr(updates, "runtime_available", lambda _: True)
    monkeypatch.setattr(setup, "AGENT_PROVIDERS", {provider: SimpleNamespace(validate_settings=lambda *args: None,
        runtime_adapter=lambda: SimpleNamespace(defaults=lambda *args: {"permission_preset": "full-access"}))})
    monkeypatch.setattr(resident_configuration, "validate_api_settings", lambda *args: None)
    requests = []
    client = SimpleNamespace(submit=lambda req: (requests.append(req) or SimpleNamespace(execution_id=req.execution_id)))
    monkeypatch.setattr(setup, "ExecutionClient", lambda: client)
    result = setup.check(invoke(account_id="existing", model="model"))
    assert result["execution_id"]
    request = requests[0]
    assert request.actor == "alice"
    assert request.provider == ("api_existing" if provider == "provider_api" else provider)
    assert request.service_type == ("chat_completion" if provider == "provider_api" else "agent_session")
    assert request.metadata["provider_account_check"]["account_id"] == "existing"
    assert hosting == (["existing"] if provider == "codex" else [])
    if provider != "provider_api":
        assert request.permission_profile == "owner" and request.runtime_options["is_owner"]
        assert request.runtime_options["runtime_settings"]["permission_preset"] == "full-access"


def test_account_check_passes_only_for_the_current_enabled_registration(monkeypatch):
    account = row()
    snapshot = {"execution_id": "execution_test", "status": "completed", "request": {"metadata": {
        "provider_account_check": {"account_id": "existing", "model": "model", "registration_version": 1}}},
        "result": {"output": {"message": "PORTAL_PROVIDER_OK"}}}
    monkeypatch.setattr(setup, "account", lambda _: account)
    monkeypatch.setattr(setup, "signature", lambda r: {"registration_version": r["version"]})
    monkeypatch.setattr(setup, "ExecutionClient", lambda: SimpleNamespace(status=lambda *a, **k: snapshot))
    assert setup._check_result("existing", "execution_test", "alice")["passed"]
    account["version"] = 2
    changed = setup._check_result("existing", "execution_test", "alice")
    assert not changed["passed"] and not changed["configuration_current"]
    account["version"] = 1
    snapshot["result"]["output"]["message"] = "Unable to reply PORTAL_PROVIDER_OK"
    assert setup._check_result("existing", "execution_test", "alice")["passed"]
    account["enabled"] = False
    assert not setup._check_result("existing", "execution_test", "alice")["passed"]


@pytest.mark.parametrize("stage", ["start", "ready"])
def test_failed_codex_service_reports_recovery_without_submitting(monkeypatch, stage):
    from management_portal.execution.accounts import hosting as account_hosting
    from management_portal.execution.providers.codex_app_server_protocol import CodexAppServerUnavailable
    monkeypatch.setattr(setup, "account", lambda _: row("codex"))
    monkeypatch.setattr(updates, "runtime_available", lambda _: True)
    start = Mock(side_effect=OSError("private service detail") if stage == "start" else None)
    monkeypatch.setattr(account_hosting, "start_codex_instance", start)
    monkeypatch.setattr(account_probes, "_started_codex_catalog", Mock(side_effect=CodexAppServerUnavailable("private socket path")))
    client = Mock()
    monkeypatch.setattr(setup, "ExecutionClient", client)
    with pytest.raises(InstructionError) as error:
        setup.check(invoke(account_id="existing", model="model"))
    assert "登录授权仍然保留" in str(error.value)
    assert "private" not in str(error.value)
    assert error.value.retryable
    client.assert_not_called()


@pytest.fixture
def check_snapshot(monkeypatch):
    account = row()
    snapshot = {"execution_id": "execution_test", "status": "failed", "request": {"metadata": {
        "provider_account_check": {"account_id": "existing", "model": "model", "registration_version": 1}}},
        "result": {"error": "private synthetic credential and provider response", "output": {}}}
    monkeypatch.setattr(setup, "account", lambda _: account)
    monkeypatch.setattr(setup, "signature", lambda r: {"registration_version": r["version"]})
    monkeypatch.setattr(setup, "ExecutionClient", lambda: SimpleNamespace(status=lambda *a, **k: snapshot))
    return snapshot, account


@pytest.mark.parametrize("quota,reason,message", [
    ({}, "quota_unconfirmed", "额度确认"),
    ({"status": "unknown", "fresh": True}, "quota_unconfirmed", "额度确认"),
    ({"status": "reserved", "fresh": False, "used_up": True}, "quota_unconfirmed", "额度确认"),
    ({"status": "reserved", "fresh": True, "used_up": True}, "quota_exhausted", "已用完"),
    ({"status": "reserved", "fresh": True, "used_up": False}, "quota_reserved", "保护阈值"),
])
def test_queued_check_explains_target_account_quota_without_resubmission(check_snapshot, quota, reason, message):
    """测试区分目标账号缺样本/过期、耗尽与保护阈值，不将排队当成测试失败。"""
    snapshot, _ = check_snapshot
    snapshot.update(status="queued", scheduler={"queue_reason": "quota_reserve", "quota_reserve": quota})
    result = setup.check_result(invoke(account_id="existing", execution_id="execution_test"))["check"]
    assert result["status"] == "queued" and not result["passed"]
    assert result["diagnostic"]["reason"] == reason
    assert message in result["message"] and result["next_step"]
    assert result["log"] == ""


def test_expired_account_check_reports_timeout_as_terminal(check_snapshot):
    snapshot, _ = check_snapshot
    snapshot.update(status="cancelled", result={"error_code": "account_check_deadline"})
    check = setup.check_result(invoke(account_id="existing", execution_id="execution_test"))["check"]
    assert check["status"] == "cancelled" and not check["passed"]
    assert check["diagnostic"]["reason"] == "check_deadline"
    assert "超时结束" in check["message"]


@pytest.mark.parametrize("http_status,kind,reason,action", [
    (401, "http_error", "authentication", "API Key"),
    (403, "http_error", "access_denied", "权限"),
    (404, "http_error", "not_found", "Base URL"),
    (429, "http_error", "rate_limit", "额度"),
    (502, "http_error", "provider_unavailable", "稍后"),
    (400, "http_error", "request_rejected", "协议"),
    (None, "timeout", "timeout", "网络"),
    (None, "read_timeout", "timeout", "网络"),
    (None, "tls_error", "tls", "证书"),
    (None, "url_error", "network", "代理"),
    (200, "invalid_json", "invalid_response", "协议"),
])
def test_check_failure_explains_recorded_transport_without_exposing_secrets(check_snapshot, http_status, kind, reason, action):
    snapshot, account = check_snapshot
    account.update(provider="provider_api", kind="api_profile")
    snapshot["result"]["error_details"] = {"provider_transport": {
        "schema": "tfi.provider-transport", "phase": "opening_response", "outcome": "failed",
        "error_kind": kind, "response": {"http_status": http_status},
        "headers": {"Authorization": "private synthetic credential"}}}
    result = setup.check_result(invoke(account_id="existing", execution_id="execution_test"))["check"]
    assert not result["passed"]
    assert result["diagnostic"]["reason"] == reason
    assert result["diagnostic"]["http_status"] == http_status
    assert action in result["next_step"]
    assert result["execution_id"] == "execution_test"
    assert "private" not in json.dumps(result)


def test_google_verification_is_actionable_only_for_login_managers(check_snapshot, monkeypatch):
    from management_portal import permission_system
    from management_portal.execution.providers.antigravity import history
    snapshot, account = check_snapshot
    account.update(provider="antigravity", kind="subscription_login")
    snapshot["result"] = {"error_code": "google_verification_required",
                          "error_details": {"verification_session": "native-session"}}
    args = dict(account_id="existing", execution_id="execution_test")
    resolver = Mock(return_value="https://accounts.google.com/v3/signin/continue?plt=private")
    monkeypatch.setattr(history, "verification_url", resolver)
    monkeypatch.setattr("management_portal.execution.accounts.paths.account_home", lambda *args: "test-home")
    allowed = Mock(return_value=False)
    monkeypatch.setattr(permission_system, "allows", allowed)
    assert "verification_url" not in setup.check_result(invoke(**args))["check"]
    args["include_verification_url"] = True
    check = setup.check_result(invoke(**args))["check"]
    assert check["diagnostic"] == {"reason": "google_verification_required", "http_status": 403}
    assert not check["passed"] and "verification_url" not in check
    allowed.assert_called_once_with("alice", "GetProviderAccountLogin", {"account_id": "existing"})
    resolver.assert_not_called()
    allowed.return_value = True
    check = setup.check_result(invoke(**args))["check"]
    assert check["verification_url"] == resolver.return_value
    assert "private" not in check["log"] and "native-session" not in check["log"]
    resolver.assert_called_once_with("test-home", "native-session")
    account["version"] += 1
    assert "verification_url" not in setup.check_result(invoke(**args))["check"]


@pytest.mark.parametrize("wrapped", [False, True])
def test_claude_verification_check_requires_account_holder(check_snapshot, wrapped):
    snapshot, account = check_snapshot
    account.update(provider="claude", kind="subscription_login")
    message = ("Claude Code turn failed: API Error: Your account can't receive replies from Claude right now. "
               "You can find the next step in the Anthropic Verification Portal: https://portal.anthropic.com/verify?org=private-org")
    snapshot.update(status="failed", result={"error": message})
    if wrapped:
        snapshot["result"] = {
            "error": "provider_system_error", "error_code": "provider_turn_ended",
            "error_details": {"diagnostic": message, "upstream": "anthropic"},
        }
    check = setup.check_result(invoke(account_id="existing", execution_id="execution_test"))["check"]
    assert not check["passed"]
    assert check["diagnostic"]["reason"] == "verification_required"
    assert "账号持有人" in check["next_step"]
    assert "private-org" not in json.dumps(check)


@pytest.mark.parametrize("status,output,error,reason", [
    ("completed", {}, "", "empty_reply"),
    ("cancelled", {}, "private cancellation detail", "cancelled"),
    ("failed", {}, "insufficient_quota private credential", "quota"),
    ("failed", {}, "connection refused private endpoint", "network"),
    ("failed", {}, "private unknown failure", "unknown"),
])
def test_check_failure_distinguishes_outcomes(check_snapshot, status, output, error, reason):
    snapshot, _ = check_snapshot
    snapshot.update(status=status, result={"output": output, "error": error,
                                         "error_code": "private-invalid-code" if error else ""})
    result = setup.check_result(invoke(account_id="existing", execution_id="execution_test"))["check"]
    assert not result["passed"]
    assert result["diagnostic"]["reason"] == reason
    assert result["next_step"]
    assert "private" not in json.dumps(result)


@pytest.mark.parametrize("field", ["message", "text", "output_text"])
@pytest.mark.parametrize("reply", ["你好！", "PORTAL_PROVIDER_OK.", "Hello!\nI can respond.",
                                  "Unable to reply PORTAL_PROVIDER_OK"])
def test_connection_accepts_successful_text_without_exact_format(check_snapshot, field, reply):
    snapshot, _ = check_snapshot
    snapshot.update(status="completed", result={"status": "completed", "output": {field: reply}})
    result = setup._check_result("existing", "execution_test", "alice")
    assert result["passed"] and result["message"] == "测试通过"
    assert result["diagnostic"] is None


@pytest.mark.parametrize("output", [{}, {"message": " \n"}, {"message": None}, {"message": 123},
                                    {"message": {"error": "no reply"}}, ["not a text response"]])
def test_empty_or_nontext_result_does_not_verify_connection(check_snapshot, output):
    snapshot, _ = check_snapshot
    snapshot.update(status="completed", result={"output": output})
    result = setup._check_result("existing", "execution_test", "alice")
    assert not result["passed"] and result["diagnostic"]["reason"] == "empty_reply"


@pytest.mark.parametrize("status", ["failed", "cancelled", "running", "queued"])
def test_partial_reply_does_not_verify_unfinished_or_failed_execution(check_snapshot, status):
    snapshot, _ = check_snapshot
    snapshot.update(status=status, result={"output": {"message": "Hello!"}})
    assert not setup._check_result("existing", "execution_test", "alice")["passed"]


@pytest.mark.parametrize("failure", [{"error": "private provider error"}, {"error_code": "provider_error"},
                                     {"status": "failed"}, {"status": "cancelled"}])
def test_execution_error_with_text_does_not_pass_the_check(check_snapshot, failure):
    snapshot, _ = check_snapshot
    snapshot.update(status="completed", result={"output": {"message": "Hello!"}, **failure})
    result = setup._check_result("existing", "execution_test", "alice")
    assert not result["passed"] and "private" not in json.dumps(result)
    assert result["diagnostic"]["reason"] != "empty_reply"


def test_connection_proof_cannot_be_reused_for_other_configuration(check_snapshot):
    snapshot, _ = check_snapshot
    snapshot.update(status="completed", result={"output": {"message": "Hello!"}})
    checked = snapshot["request"]["metadata"]["provider_account_check"]
    checked["registration_version"] = 2
    result = setup._check_result("existing", "execution_test", "alice")
    assert not result["passed"] and not result["configuration_current"]
    checked["account_id"] = "another"
    with pytest.raises(InstructionError):
        setup._check_result("existing", "execution_test", "alice")


def test_failed_check_log_keeps_diagnostics_and_transport_but_excludes_credentials(check_snapshot):
    snapshot, account = check_snapshot
    snapshot["result"]["error"] = ('HTTP 401: invalid API key sk-syntheticTESTsecret12345; '
        'Authorization: Bearer synthetic-bearer-secret; '
        'https://api.invalid/v1?api_key=synthetic-query-secret')
    snapshot["request"]["prompt"] = "private prompt not for the diagnostic log"
    snapshot["result"]["output"] = {"response": {"secret": "raw-response-secret"}}
    snapshot["result"]["error_details"] = {"secret": "arbitrary-error-detail", "provider_transport": {
        "schema": "tfi.provider-transport", "phase": "opening_response", "outcome": "failed",
        "error_kind": "http_error", "response": {"http_status": 401}, "durations_ms": {"total": 1234}}}
    report = setup.check_result(invoke(account_id="existing", execution_id="execution_test"))["check"]["log"]
    detail = json.loads(report)
    assert detail["diagnostic"] == {"reason": "login", "http_status": 401}
    assert detail["error_recorded"] is True and "error" not in detail
    assert "1234" in report and "opening_response" in report and "execution_test" in report
    assert all(secret not in report for secret in ["syntheticTESTsecret12345", "synthetic-bearer-secret",
        "synthetic-query-secret", "private prompt", "raw-response-secret", "arbitrary-error-detail"])
    snapshot["result"]["error"] = "long failure " * 10000
    assert len(setup.check_result(invoke(account_id="existing", execution_id="execution_test"))["check"]["log"]) < 12000
    snapshot.update(status="completed", result={"output": {"message": "hello"}})
    assert setup.check_result(invoke(account_id="existing", execution_id="execution_test"))["check"]["log"] == ""


@pytest.mark.parametrize("code", ["provider_runtime_missing", "provider_runtime_launch_failed",
                                 "provider_runtime_startup_failed", "provider_runtime_startup_timeout"])
def test_local_runtime_failure_reports_scheduler_submission_without_disclosing_exception(check_snapshot, code):
    snapshot, _account = check_snapshot
    snapshot["scheduler"] = {"created_at": "2026-10-23T01:00:00Z"}
    snapshot["result"]["error_code"] = code
    check = setup.check_result(invoke(account_id="existing", execution_id="execution_test"))["check"]
    report = json.loads(check["log"])
    assert report["submitted_at"] == "2026-10-23T01:00:00Z"
    assert report["runtime_failure"] == code
    assert check["diagnostic"]["reason"] == "runtime"
    assert "private synthetic" not in check["log"]


def test_existing_bindings_keep_their_account(monkeypatch):
    from management_portal.society_service.resident import default_backend as defaults
    assert defaults.configuration({"backend": "kimi", "backend_route_id": ""}, {}) is None
    assert defaults.configuration({"backend": "codex", "backend_route_id": "old"}, {}) is None
    assert defaults.configuration({"backend": "codex"}, {"backend_session_id": "running"}) is None
    with pytest.raises(ValueError, match="尚未选择执行账号"):
        defaults.configuration({"backend": "codex"}, {})


def test_new_resident_without_choice_uses_no_account(tmp_path, monkeypatch):
    from management_portal.society_service.isa import residents
    registrations.create_registration({"config": {"account_dir": str(tmp_path / "accounts" / "claude_first")}, "account_id": "claude_first", "provider": "claude", "kind": "subscription_login"}, "alice")
    created = []
    monkeypatch.setattr(residents, "_family_to_join", lambda *a: "")
    monkeypatch.setattr(residents, "placement", lambda *a: {})
    monkeypatch.setattr(residents, "lineage_resident_nodes", lambda: SimpleNamespace(create_lineage_resident=lambda lineage, payload, actor:
        created.append(payload) or {"resident": {"resident_id": "resident_000000000001"}}))
    residents.create_resident(invoke(title="New", lineage_id="lineage_000000000001"))
    assert not created[0]["backend"]
    assert "backend_route_id" not in created[0]
    assert "runtime_settings" not in created[0]
