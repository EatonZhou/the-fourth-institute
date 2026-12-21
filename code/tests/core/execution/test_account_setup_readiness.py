"""执行账号的冷启动与模型目录就绪检查。

:module: execution.providers
:design: decision_e587fe1c472e
:profiles: local.fixture
:risk: no-external-side-effects
"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from management_portal.execution.providers import account_probes
from management_portal.execution.providers.codex_app_server_protocol import CodexAppServerUnavailable
from management_portal.execution.accounts import setup as account_setup


class AccountSetupReadinessTests(unittest.TestCase):
    def test_cold_service_waits_for_catalog_before_check(self):
        """冷启动时等待服务提供模型目录后再完成账号检查。"""
        info = {"models": ["model"], "default_model": "model"}
        with patch.object(account_setup, "catalog", side_effect=[
            CodexAppServerUnavailable("socket not listening"), info
        ]) as catalog, patch.object(account_probes.time, "sleep") as sleep:
            self.assertEqual(account_probes._started_codex_catalog({"account_id": "test"}, account_setup.catalog), info)
        self.assertEqual(catalog.call_count, 2)
        sleep.assert_called_once()

    def test_unavailable_service_remains_an_error_after_deadline(self):
        """就绪期限耗尽后仍报告服务不可用，不继续重试。"""
        with patch.object(account_setup, "catalog", side_effect=CodexAppServerUnavailable("down")), \
                patch.object(account_probes.time, "monotonic", side_effect=[0, 30]), \
                patch.object(account_probes.time, "sleep") as sleep:
            with self.assertRaises(CodexAppServerUnavailable):
                account_probes._started_codex_catalog({"account_id": "test"}, account_setup.catalog)
        sleep.assert_not_called()

    def test_invalid_catalog_is_not_retried(self):
        """模型目录内容无效时直接失败，不按启动延迟重试。"""
        with patch.object(account_setup, "catalog", side_effect=ValueError("invalid model")), \
                patch.object(account_probes.time, "sleep") as sleep:
            with self.assertRaisesRegex(ValueError, "invalid model"):
                account_probes._started_codex_catalog({"account_id": "test"}, account_setup.catalog)
        sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()


def test_jev_account_check_submits_required_typed_question(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from management_portal.execution.providers.ai_provider_registry import shared_ai_provider_registry
    from management_portal.execution.resident import configuration as resident_configuration
    row = {"account_id": "jev", "provider": "provider_api", "kind": "api_profile", "enabled": True, "config": {"api_id": "jev"}}
    monkeypatch.setattr(account_setup, "account", lambda account: row)
    monkeypatch.setattr(account_setup.provider_updates, "runtime_available", lambda provider: True)
    monkeypatch.setattr(account_setup.provider_updates, "STATE_ROOT", tmp_path)
    monkeypatch.setattr(account_setup, "catalog", lambda row: {"default_model": "jev-latest"})
    monkeypatch.setattr(account_setup, "signature", lambda row: {})
    monkeypatch.setattr(resident_configuration, "validate_api_settings", lambda *args: None)
    monkeypatch.setattr(shared_ai_provider_registry, "get", lambda route: {"kind": "typesafe_system_one"})
    requests = []
    def submit(request):
        requests.append(request)
        return SimpleNamespace(execution_id="test-execution")
    monkeypatch.setattr(account_setup, "ExecutionClient", lambda: SimpleNamespace(submit=submit))
    inv = SimpleNamespace(caller="alice", argument=lambda name: "jev" if name == "account_id" else None)
    account_setup.check(inv)
    assert requests[0].runtime_options["parameters"]["questions"]["greeting"]["type"] == "noul"
    assert requests[0].provider == "jev"


def test_kimi_service_account_check_explains_a_missing_shared_service(monkeypatch):
    """Kimi 服务账号在本站没有共享服务模型 API 时给出明确原因，不提交注定失败的测试

    :design: decision_d40f59f5508f
    """
    from types import SimpleNamespace
    import pytest
    from management_portal.execution.providers import kimi_code_server
    from management_portal.hatg.contracts import InstructionError
    row = {"account_id": "kimi", "provider": "kimi", "kind": "service", "enabled": True, "config": {}, "route_id": ""}
    monkeypatch.setattr(account_setup, "account", lambda account: row)
    monkeypatch.setattr(account_setup.provider_updates, "runtime_available", lambda provider: True)
    monkeypatch.setattr(kimi_code_server, "provider_profile", lambda: (_ for _ in ()).throw(RuntimeError("missing")))
    monkeypatch.setattr(account_setup, "ExecutionClient", lambda: pytest.fail("must not submit a check"))
    inv = SimpleNamespace(caller="alice", argument=lambda name: "kimi" if name == "account_id" else None)
    with pytest.raises(InstructionError) as raised:
        account_setup.check(inv)
    assert raised.value.details["reason"] == "account.service_unconfigured"
    assert not kimi_code_server.service_configured()


def test_empty_route_service_check_keeps_explicit_account_selection(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from management_portal.execution.providers import kimi_code_server
    from management_portal.execution.providers import service_units as portal_service_units
    from management_portal.execution.accounts import adapters as account_adapters, accounts, registrations as account_registrations
    row = {'account_id': 'kimi_default', 'provider': 'kimi', 'kind': 'service',
           'enabled': True, 'config': {}, 'route_id': '', 'max_concurrency': 1}
    monkeypatch.setattr(account_setup, 'account', lambda _: row)
    monkeypatch.setattr(account_setup.provider_updates, 'runtime_available', lambda _: True)
    monkeypatch.setattr(account_setup.provider_updates, 'STATE_ROOT', tmp_path)
    monkeypatch.setattr(kimi_code_server, 'service_configured', lambda: True)
    monkeypatch.setattr(portal_service_units, 'start_kimi_service', lambda **kw: None)
    monkeypatch.setattr(account_setup, 'catalog', lambda _: {'default_model': 'kimi-k2.6'})
    monkeypatch.setattr(account_setup, 'signature', lambda _: {})
    definition = SimpleNamespace(account_probe=account_setup.account_probe('kimi'), validate_settings=lambda *a: None, operations={'turn'}, accepts_routes=True,
        runtime_adapter=lambda: SimpleNamespace(defaults=lambda *a: {}))
    monkeypatch.setitem(account_setup.AGENT_PROVIDERS, 'kimi', definition)
    monkeypatch.setattr(account_registrations, 'registrations', lambda _: [row])
    selected = []
    def submit(request):
        registry = accounts.ExecutionAccounts((account_adapters.KimiAccounts(),))
        selected.append(registry.resolve(request.provider, request.session.backend_route_id, request.runtime_options))
        return SimpleNamespace(execution_id='service-check')
    monkeypatch.setattr(account_setup, 'ExecutionClient', lambda: SimpleNamespace(submit=submit))
    inv = SimpleNamespace(caller='alice', argument=lambda n: 'kimi_default' if n == 'account_id' else None)
    account_setup.check(inv)
    assert selected[0].account_id == 'kimi_default'


def test_preparation_does_not_start_a_refreshed_instance_twice(monkeypatch):
    """刷新配置已重启服务时只等就绪，不再启动一次。"""
    from management_portal.execution.accounts import hosting
    from management_portal.execution.providers.codex import api_accounts

    row = {"kind": "api_profile", "account_id": "example"}
    starts = []
    monkeypatch.setattr(hosting, "start_codex_instance", starts.append)

    def refresh(rows):
        assert rows == [row]
        hosting.start_codex_instance(row["account_id"])
        return [row["account_id"]]

    monkeypatch.setattr(api_accounts, "refresh", refresh)
    monkeypatch.setattr(account_probes, "_started_codex_catalog", lambda row, catalog: catalog(row))
    assert account_probes.prepare_codex(row, lambda _: {"default_model": "test"}) == {"default_model": "test"}
    assert starts == ["example"]
