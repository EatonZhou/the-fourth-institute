"""Fork inherits source policy and trace with target Provider/account settings.

:module: operations.runtime
"""
from __future__ import annotations

from management_portal.society_service.resident import prompt_domain as resident_prompt_domain
import pytest

from management_portal.execution.resident import runtime_settings as resident_runtime_settings; from management_portal.execution.providers.codex import runtime_settings as codex_runtime_settings
from management_portal.society_service.resident import catalog as resident_catalog, record_domain as resident_record_domain, runtime_domain as resident_runtime_domain
from management_portal.society_service.resident import domain as backend
from tests.support.resident_execution_test_support import resident_record  # noqa: F401 - fixture

INHERITED_KEYS = (
    "model", "reasoning_effort", "service_tier",
    "permission_preset",
    "prompt_injection", "allow_subagents", "agent_harness",
)


def test_fork_inherits_every_runtime_setting_of_the_source(resident_record) -> None:  # noqa: F811
    """Fork 继承来源会话的账号与运行设置

    Fork 出的 Resident 继承来源会话的全部运行设置，不只是模型。

    :module: resident.fork-handoff
    :importance: P1
    :design: decision_5bf5bfbd52cb, decision_b1ab45c4b3ec
    """
    from tests.support.fork_context_test_support import record_session_turn

    source_settings = resident_runtime_settings.effective_settings(
        resident_runtime_settings.mark_portal_manual_authority(
            resident_runtime_settings.merge_settings(
                resident_runtime_domain.read_resident_runtime_settings(resident_record),
                {
                    "model": "gpt-5.6-sol",
                    "reasoning_effort": "xhigh",
                    "service_tier": "priority",
                    "permission_preset": "full-access",
                    "prompt_injection": {"preset": "pure"},
                    "allow_subagents": True,
                    "allow_request_permission": False,
                },
                actor="CASE-A",
                updated_at="2026-09-30T10:00:00Z",
            ),
            actor="CASE-A",
            updated_at="2026-09-30T10:00:00Z",
        )
    )
    resident_runtime_domain.write_resident_runtime_settings(resident_record, source_settings)
    resident_record_domain.save_resident_record(resident_record)
    record_session_turn(resident_record)

    created = backend.create_resident_full_context_fork(
        str(resident_record["resident_id"]), "CASE-A", defer_backend_start=True,
    )
    child = resident_catalog.get_catalog().get(created["resident_id"])
    persisted = resident_runtime_domain.read_resident_runtime_settings(child)

    for key in INHERITED_KEYS:
        assert persisted.get(key) == source_settings.get(key), key
    assert set(persisted).isdisjoint(resident_runtime_settings.DERIVED_PERMISSION_FIELDS)
    assert codex_runtime_settings.codex_cli_overrides(persisted)["sandbox"] == "danger-full-access"
    assert persisted["permission_preset"] == "full-access"
    assert persisted["allow_request_permission"] is False


def _full_access_settings() -> dict:
    return resident_runtime_settings.effective_settings(
        resident_runtime_settings.merge_settings({}, {
            "backend": "claude",
            "model": "claude-opus-5-5",
            "reasoning_effort": "xhigh",
            "permission_preset": "full-access",
            "prompt_injection": {"preset": "full"},
            "allow_subagents": True,
        })
    )


def _inherit() -> tuple[dict, dict]:
    source_settings = _full_access_settings()
    # The target Lineage's own defaults differ from the source on purpose.
    target_defaults = resident_runtime_settings.merge_settings({}, {
        "backend": "claude", "model": "sonnet", "reasoning_effort": "medium",
        "permission_preset": "", "prompt_injection": {"preset": "standard"}, "allow_subagents": False,
    })
    inherited = resident_runtime_domain.fork_runtime_settings(
        source_settings, target_defaults,
        actor="CASE-A", updated_at="2026-09-30T10:00:00Z",
    )
    return inherited, source_settings


def test_fork_into_another_lineage_inherits_source_settings_not_target_defaults() -> None:
    """Fork 继承来源会话的账号与运行设置

    Fork 到另一个 Lineage 时，运行设置取自来源会话，而不是目标 Lineage 的默认值。

    :module: resident.fork-handoff
    :importance: P1
    :design: decision_5bf5bfbd52cb, decision_b1ab45c4b3ec
    """
    inherited, source_settings = _inherit()

    for key in INHERITED_KEYS:
        assert inherited.get(key) == source_settings.get(key), key


def test_fork_caller_does_not_change_source_permissions() -> None:
    """Fork 继承来源会话的账号与运行设置

    Fork 的权限设置来自 Resident 预设，不因发起者而改变。

    :module: resident.fork-handoff
    :importance: P1
    :design: decision_5bf5bfbd52cb, decision_b1ab45c4b3ec
    """
    inherited, _source = _inherit()

    assert inherited["model"] == "claude-opus-5-5"
    from management_portal.execution.native.options import ClaudeOptions

    assert set(inherited).isdisjoint(resident_runtime_settings.DERIVED_PERMISSION_FIELDS)
    assert ClaudeOptions().native_permission_mode(inherited) == "bypassPermissions"
    assert inherited["permission_preset"] == "full-access"


@pytest.mark.parametrize("provider", ["claude", "kimi", "dsh", "opencode", "provider_api"])
@pytest.mark.parametrize("mode", ["full", "recent"])
def test_cross_provider_fork_keeps_trace_and_uses_target_account(resident_record, monkeypatch, provider, mode):
    """跨 Provider 分叉保留上下文轨迹并使用目标账号"""
    from management_portal.execution.providers.ai_provider_registry import AIProviderRegistry
    from management_portal.execution.accounts.accounts import default_execution_accounts
    from management_portal.execution.agent_data.data_store import get_agent_data_store
    from management_portal.execution.providers.catalog import AgentProvider
    from management_portal.society_service.resident import backend as resident_backend, execution_work as resident_execution_work
    from tests.support.fork_context_test_support import record_session_turn
    from tests.support.model_api_test_support import register_accounts, register_apis

    register_apis({"id": "deepseek_primary", "provider": "deepseek",
                   "kind": "openai_compatible_chat", "enabled": True,
                   "default_model": "dsh-model", "models": [{"id": "dsh-model"}],
                   "routes": [{"backend": "dsh", "route_id": "deepseek"}]})

    monkeypatch.setattr(AIProviderRegistry, "entries", lambda self: [
        {"id": "anthropic", "provider": "anthropic", "kind": "claude_code_subscription", "enabled": True},
        {"id": "deepseek_primary", "provider": "deepseek", "kind": "openai_compatible_chat", "enabled": True,
         "default_model": "dsh-model", "models": [{"id": "dsh-model"}]},
    ])
    monkeypatch.setattr(AIProviderRegistry, "get", lambda self, route: next(
        (entry for entry in self.entries() if entry["id"] == route), None))
    monkeypatch.setattr(AgentProvider, "catalog", lambda self, route="": {
        "models": [f"{self.provider}-model"], "default_model": f"{self.provider}-model",
        "efforts_by_model": {}, "capabilities": {},
    })
    if provider == "opencode":
        # The isolated site seeds no OpenCode account.
        register_accounts({"account_id": "opencode_zen_free", "provider": "opencode", "kind": "service",
                           "route_id": "zen_free"})
    source_ids = record_session_turn(resident_record, question="Keep the cross-provider marker")
    account = (default_execution_accounts().get("deepseek_primary") if provider == "provider_api"
               else next(a for a in default_execution_accounts().accounts() if a.provider == provider))
    source_settings = resident_runtime_domain.read_resident_runtime_settings(resident_record)
    args = {"provider": provider, "backend_route_id": account.account_id}
    if mode == "full":
        created = backend.create_resident_full_context_fork(resident_record["resident_id"], "CASE-A", **args)
    else:
        created = backend.create_resident_context_fork(resident_record["resident_id"], "CASE-A", 1, **args)
    child = resident_catalog.get_catalog().get(created["resident_id"])
    assert child["backend"] == provider
    assert child["backend_route_id"] == account.route_id
    assert resident_backend.execution_backend(child) == provider
    settings = resident_runtime_domain.read_resident_runtime_settings(child)
    assert "backend" not in settings
    assert settings["model"] == ("dsh-model" if provider == "provider_api" else f"{provider}-model")
    assert settings["reasoning_effort"] == ""
    assert resident_runtime_domain.read_resident_runtime_settings(resident_record) == source_settings
    snapshot = get_agent_data_store().agent_context_snapshot(child["resident_id"])
    assert [s["segment_id"] for s in snapshot["segments"]] == source_ids
    if child["session_state"] == "creating":
        assert resident_execution_work.read(child)["operation"] == "context_fork_create"

    if provider == "provider_api":
        from management_portal.society_service.resident import execution_domain as execution
        from management_portal.execution.contracts import SystemInstructions
        monkeypatch.setattr(execution, "_prepare_resident_prompt", lambda record, job: {
            **job, "actual_sent_prompt": job["raw_message"]})
        monkeypatch.setattr(resident_prompt_domain, "resident_system_instructions", lambda *a: SystemInstructions())
        prepared = execution._portable_context_execution(child, {"actor": "CASE-A", "raw_message": "Continue"})
        request = execution._build_resident_execution_request(child, prepared)
        assert any(msg["role"] == "user" and {"type": "input_text", "text": "Keep the cross-provider marker"} in msg["content"]
                   for msg in request.runtime_options["messages"][:-1])
        assert request.runtime_options["messages"][-1] == {"role": "user", "content": "Continue"}
        assert request.provider == account.route_id

    if mode == "full":
        returned = backend.create_resident_full_context_fork(
            child["resident_id"], "CASE-A", provider="codex", backend_route_id="zero", defer_backend_start=True,
        )
        codex_child = resident_catalog.get_catalog().get(returned["resident_id"])
        assert codex_child["backend"] == "codex"
        assert codex_child["backend_route_id"] == "zero"
        assert resident_runtime_domain.read_resident_runtime_settings(codex_child)["model"] != settings["model"]
        assert [s["segment_id"] for s in get_agent_data_store().agent_context_snapshot(codex_child["resident_id"])["segments"]] == source_ids


def test_model_api_fork_requires_an_account_when_switching_provider(resident_record):
    """切换到 Model API 创建分叉时必须选择账号"""
    from tests.support.fork_context_test_support import record_session_turn

    record_session_turn(resident_record)
    with pytest.raises(ValueError, match="切换到 Model API 时必须选择账号"):
        backend.create_resident_full_context_fork(resident_record["resident_id"], "CASE-A", provider="provider_api")


def test_compacted_fork_checks_target_provider_before_creating(resident_record):
    """压缩分叉在创建前检查目标 Provider 支持能力"""
    from tests.support.fork_context_test_support import record_session_turn

    record_session_turn(resident_record)
    with pytest.raises(ValueError, match="目标 Provider kimi 不支持压缩继承"):
        backend.create_resident_compacted_context_fork(resident_record["resident_id"], "CASE-A", provider="kimi")

@pytest.mark.parametrize("target", ["claude", "kimi", "opencode", "provider_api"])
def test_cross_provider_inheritance_clears_native_values_before_target_merge(monkeypatch, target):
    from copy import deepcopy
    from management_portal.society_service.resident import fork_domain as resident_fork_domain
    from management_portal.execution.providers.catalog import AGENT_PROVIDERS
    original = {"model": "source-model", "reasoning_effort": "xhigh", "service_tier": "priority",
        "collaboration_mode": "plan", "backend_options": {"source-option": "value"},
        "permission_preset": "full-access", "allow_subagents": True,
        "prompt_context": {"system_prompt": "Keep instruction", "messages": [{"role": "user", "content": "source history"}]}}
    before = deepcopy(original)
    # This domain consumes the runtime owner's already effective settings.
    def source_settings(value, *, backend):
        assert backend == "codex"
        return deepcopy(value)

    monkeypatch.setattr(resident_runtime_settings, "effective_settings", source_settings)
    monkeypatch.setattr(resident_runtime_domain, "read_resident_runtime_settings", lambda _: original)
    monkeypatch.setattr(resident_runtime_domain, "resident_runtime_defaults", lambda _: {})
    monkeypatch.setattr(resident_runtime_domain, "derived_resident_runtime_defaults", lambda *a, **k: {})
    received = {}
    class Merged(Exception):
        pass
    def merge(source, defaults, **options):
        assert options["backend"] == target
        received.update(source)
        raise Merged()
    monkeypatch.setattr(resident_runtime_domain, "fork_runtime_settings", merge)
    with pytest.raises(Merged):
        resident_fork_domain.inherit_derived_resident_runtime_from_source({}, {"backend": target},
            {"backend": "codex"}, None, "CASE-A", "2026-11-29T00:00:00Z")
    assert not ({"model", "reasoning_effort", "service_tier", "collaboration_mode", "backend_options"} & received.keys())
    assert received["prompt_context"] == {"system_prompt": "Keep instruction"}
    definition = AGENT_PROVIDERS.get(target)
    if definition:
        capabilities = definition.runtime_capabilities()
        expected = resident_runtime_settings.carried_permission_preset("full-access", capabilities["permission_presets"])
        assert received.get("permission_preset") == (expected or None)
        if "subagents" not in capabilities["harness_capabilities"]:
            assert received["allow_subagents"] is False
    else:
        assert "permission_preset" not in received
        assert received["allow_subagents"] is False
    assert original == before
