"""Shared fixtures and builders for session restart."""

from __future__ import annotations

from management_portal.society_service.resident import prompt_domain as resident_prompt_domain
from management_portal.execution.providers.catalog import AGENT_PROVIDERS
from management_portal.society_service.resident import backend as resident_backend
from management_portal.society_service.resident import catalog as resident_catalog
from management_portal.society_service.resident import conversation_stream as resident_conversation_stream
from management_portal.society_service.resident import execution_work as resident_execution_work
from management_portal.society_service.domain_ports import execution_port
import json
from pathlib import Path
from contextlib import nullcontext
from types import SimpleNamespace
from management_common.instance.manifest import load as load_instance
import pytest
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.society_service.resident import domain as resident_domain
from management_portal.society_service.resident import access as resident_access, input_queue_domain as resident_input_queue_domain, record_domain as resident_record_domain, runtime_domain as resident_runtime_domain
from management_portal.society_service.resident import restart_domain as resident_restart_domain, session_backend_domain as resident_session_backend_domain
from management_portal.execution.providers.codex import runtime_settings as codex_runtime_settings
from tests.support.model_api_test_support import DEEPSEEK_PRIMARY, register_apis


def _bind(
    store: AgentDataStore,
    binding_id: str,
    provider: str,
    backend_session_id: str,
    *,
    backend_route_id: str = "",
) -> None:
    session = store.ensure_provider_session(
        provider=provider,
        backend_route_id=backend_route_id,
        backend_session_id=backend_session_id,
        agent_id=binding_id,
        actor_ref="test",
    )
    store.bind_provider_session(binding_id, session["provider_session_ref"])


class ExecutionStub(SimpleNamespace):
    def resolve_account(self, provider, route="", **kwargs):
        definition = AGENT_PROVIDERS[provider]
        route = route or definition.unqualified_route() or ("zero" if provider == "codex" else "")
        return {"account_id": route, "backend_route_id": route,
                "capacity_key": f"codex:{route}" if provider == "codex" else f"account:{provider}:{route}",
                "quota_protection_enabled": provider == "codex"}

    def runtime_catalog(self, **kwargs):
        return {"backends": [{"provider": p.provider, "routes": [{"backend_route_id": p.default_route, "label": p.label}]}
                              for p in AGENT_PROVIDERS.values()]}


def _restart_domain(
    monkeypatch: pytest.MonkeyPatch,
    *,
    source_provider: str = "codex",
    source_route: str = "zero",
) -> tuple[dict, list[dict], list[dict]]:
    # These restart cases omit the account and use the fixture's registered Claude API route.
    instance = load_instance()
    site = instance.site_settings()
    defaults = site.setdefault('deployment', {}).setdefault('providers', {}).setdefault('default_routes', {})
    defaults['claude'] = DEEPSEEK_PRIMARY['id']
    (instance.root / 'site.json').write_text(json.dumps(site), encoding='utf-8')
    register_apis(DEEPSEEK_PRIMARY)
    configuration = ExecutionStub()
    monkeypatch.setattr(resident_restart_domain, "resolve_account_configuration", configuration.resolve_account)
    monkeypatch.setattr(resident_backend, "resolve_account_configuration", configuration.resolve_account)
    monkeypatch.setattr(resident_restart_domain, "runtime_configuration_catalog", configuration.runtime_catalog)
    monkeypatch.setattr(resident_input_queue_domain, "sync_resident_quota_overrides", lambda _records: True)
    monkeypatch.setattr(
        execution_port,
        "health",
        lambda: {
            "scheduler": {
                "capacity_partitions": {
                    "codex:zero": {
                        "quota_reserve": {
                            "status": "reserved",
                            "remaining": 2.0, "remaining_percent": 2.0, "fresh": True,
                            "observed_at": 1.0,
                        },
                    },
                    "codex:one": {
                        "quota_reserve": {
                            "status": "reserved",
                            "remaining": 2.0, "remaining_percent": 2.0, "fresh": True,
                            "observed_at": 1.0,
                        },
                    },
                },
            },
        },
    )
    monkeypatch.setattr(
        execution_port,
        "configure_binding_quota_overrides",
        lambda policies: {"updated": len(policies)},
    )
    monkeypatch.setattr(
        execution_port,
        "forget_binding_quota_overrides",
        lambda binding_ids: {"removed": len(binding_ids)},
    )
    record = {
        "resident_id": "resident_aaaaaaaaaaaa",
        "backend": source_provider,
        "backend_route_id": source_route,
        "title": "Restart target",
        "intake_open": False,
        "workspace_path": str(load_instance().root / "restart-target-workspace"),
    }
    history = AgentDataStore()
    monkeypatch.setattr(execution_port, "agent_context_snapshot", history.agent_context_snapshot)
    monkeypatch.setattr(execution_port, "delivery_context_snapshot", history.delivery_context_snapshot)
    history.append_agent_segments(record['resident_id'], [
        history.put_segment(segment_type='input', content='old request'),
        history.put_segment(segment_type='model', content='old result'),
    ], actor_ref='test')
    source_session = history.ensure_provider_session(
        provider=source_provider, backend_route_id=source_route,
        backend_session_id="session_old", agent_id=record["resident_id"], actor_ref="alice",
    )
    history.bind_provider_session("resident:" + record["resident_id"], source_session["provider_session_ref"],
                                  harness_tool_names=("hatg_instruction",))
    runtime_settings = {
        "backend": "codex",
        "model": "gpt-6-astra",
        "reasoning_effort": "xhigh",
        "service_tier": "priority",
    }
    monkeypatch.setattr(resident_prompt_domain, "resident_agents_instruction_block", lambda record: "<resident-identity>Restart target</resident-identity>")
    monkeypatch.setattr(resident_runtime_domain, "resident_runtime_identity_block", lambda record: "<resident-runtime-identity>Restart target</resident-runtime-identity>")
    monkeypatch.setattr(
        resident_runtime_domain,
        "read_resident_runtime_settings",
        lambda *_args, **_kwargs: dict(runtime_settings),
    )
    monkeypatch.setattr(
        resident_runtime_domain,
        "write_resident_runtime_settings",
        lambda _record, value: runtime_settings.update(value) or dict(runtime_settings),
    )
    monkeypatch.setattr(
        codex_runtime_settings,
        "codex_runtime_catalog",
        lambda **_kwargs: {
            "models": ["gpt-6-astra", "gpt-5.6-sol"],
            "default_model": "gpt-6-astra",
            "default_reasoning_effort": "xhigh",
            "efforts_by_model": {
                "gpt-6-astra": ["high", "xhigh"],
                "gpt-5.6-sol": ["high", "xhigh"],
            },
            "default_efforts_by_model": {
                "gpt-6-astra": "xhigh",
                "gpt-5.6-sol": "high",
            },
            "service_tiers_by_model": {
                "gpt-6-astra": [{"id": "priority"}],
                "gpt-5.6-sol": [{"id": "priority"}],
            },
        },
    )
    operations: list[dict] = []
    saved: list[dict] = []
    target = resident_domain.ResidentRuntimeTarget(
        resident_id=record["resident_id"],
        record=record,
    )
    monkeypatch.setattr(
        resident_record_domain,
        "resolve_resident_runtime_target",
        lambda *_args, **_kwargs: target,
    )
    monkeypatch.setattr(resident_access, "can_manage", lambda *_args: True)
    monkeypatch.setattr(
        resident_backend,
        "session_record",
        lambda *_args, **_kwargs: history.provider_binding("resident:" + record["resident_id"]),
    )
    monkeypatch.setattr(resident_execution_work, "read", lambda *_args: {})
    monkeypatch.setattr(resident_execution_work, "is_active", lambda *_args: False)
    monkeypatch.setattr(
        resident_conversation_stream.get_repository(),
        "current_state",
        lambda *_args, **_kwargs: {"intake_state": "closed"},
    )
    monkeypatch.setattr(
        resident_restart_domain,
        "_session_restart_runtime_options",
        lambda *_args, **_kwargs: {},
    )
    monkeypatch.setattr(
        resident_runtime_domain,
        "resident_working_directory",
        lambda *_args, **_kwargs: Path("/tmp/restart-target"),
    )
    monkeypatch.setattr(
        resident_conversation_stream.get_repository(),
        "snapshot",
        lambda *_args, **_kwargs: {
            "messages": [
                {"role": "user", "content_parts": [{"type": "text", "text": "old request"}]},
                {"role": "agent", "content_parts": [{"type": "text", "text": "old result"}]},
            ]
        },
    )

    original_build = resident_session_backend_domain.build_backend_session_operation_request
    def build_request(**kwargs):
        operations.append(kwargs)
        return original_build(**kwargs)
    monkeypatch.setattr(resident_session_backend_domain, "build_backend_session_operation_request", build_request)
    def enqueue(_resident_id, steps):
        operations[-1]["step"] = steps[0]
        return "operation_restart"
    monkeypatch.setattr(resident_record_domain, "lifecycle_operations", lambda: SimpleNamespace(pending=lambda *_: False, enqueue=enqueue))
    monkeypatch.setattr(resident_catalog.get_catalog().state_store, "transaction", lambda commit: commit())
    def resolve_account(provider, route="", **kwargs):
        definition = AGENT_PROVIDERS[provider]
        route = route or definition.default_route or ("zero" if provider == "codex" else "")
        return {"account_id": route, "backend_route_id": route, "capacity_key": f"codex:{route}" if provider == "codex" else f"account:{provider}:{route}",
                "quota_protection_enabled": provider == "codex"}
    monkeypatch.setattr(execution_port, "service", lambda: ExecutionStub(
        resolve_account=resolve_account,
        resume=lambda *args, **kwargs: {"status": "completed", "result": {"status": "completed", "backend_session_id": "session_new"}},
        submit=lambda *_: pytest.fail("Accepted execution must be resumed"),
    ))
    monkeypatch.setattr(
        resident_backend,
        "session_record_for_binding",
        lambda binding_id: {
            "provider": operations[-1]["backend"],
            "backend_session_id": "session_new",
            "backend_route_id": operations[-1].get("backend_route_id", ""),
        } if binding_id.startswith("session-restart:") else {},
    )
    monkeypatch.setattr(
        resident_backend,
        "replace_with_prepared_session",
        lambda *_args, **_kwargs: {
            "previous_binding": {"provider_session_ref": "provider_old"},
            "current_binding": {"provider_session_ref": "provider_new"},
        },
    )
    monkeypatch.setattr(resident_record_domain, "state_lock", nullcontext)
    monkeypatch.setattr(resident_record_domain, "find_resident", lambda *_args: record)
    monkeypatch.setattr(resident_record_domain, "find_resident_canonical", lambda *_args: record)

    def save_record(value, *, commit_configuration=False, commit_intake=False):
        from management_portal.society_service.resident.storage import validate_record_fields
        validate_record_fields(value)
        resident_backend.validate_resident_session_identity(value)
        record.update(value)
        saved.append(dict(value))

    monkeypatch.setattr(
        resident_record_domain,
        "save_resident_record",
        save_record,
    )
    monkeypatch.setattr(
        resident_backend,
        "discard_prepared_session",
        lambda *_args: None,
    )
    return record, operations, saved


def _model_api_restart(monkeypatch, *, protocol='openai_compatible_chat'):
    from management_portal.execution.providers.ai_provider_registry import shared_ai_provider_registry
    record, operations, saved = _restart_domain(monkeypatch)
    entry = {'id': 'test-api', 'kind': protocol, 'enabled': True, 'default_model': 'api-model', 'models': [{'id': 'api-model'}]}
    monkeypatch.setattr(shared_ai_provider_registry, 'get', lambda _: entry)
    original = resident_restart_domain.resolve_account_configuration
    def resolve(provider, route='', **kwargs):
        if provider == 'test-api':
            return {'account_id': 'test-api', 'backend_route_id': 'test-api', 'quota_protection_enabled': False}
        return original(provider, route, **kwargs)
    monkeypatch.setattr(resident_restart_domain, 'resolve_account_configuration', resolve)
    monkeypatch.setattr(resident_backend, 'resolve_account_configuration', resolve)
    monkeypatch.setattr(resident_restart_domain, 'runtime_configuration_catalog', lambda: {'backends': [
        {'provider': 'codex', 'label': 'Codex', 'operations': ['fork'], 'routes': [{'backend_route_id': 'zero', 'label': 'zero'}]},
        {'provider': 'provider_api', 'label': 'Model API', 'operations': [], 'routes': [{'backend_route_id': 'test-api', 'label': 'test-api', 'account_id': 'test-api'}]},
    ]})
    return record, operations, saved
