"""Shared test fixtures for conversation account resolution batch."""

from __future__ import annotations
from dataclasses import replace
import pytest
from management_portal.execution.providers import model_api_store
from management_portal.execution.accounts import registrations as account_registrations; from management_portal.execution.providers import catalog as provider_catalog
from management_portal.execution.accounts.monitor import AccountMonitor
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.society_service.resident import catalog as resident_catalog
from management_portal.society_service.lineage import aggregate as lineage_aggregate
from tests.support.society_service_test_support import _install_isolated_portal_access, publish_registered_lineage_members
from tests.support.agent_conversation_index_backend_test_support import _lineage_definition
from tests.support.agent_data_store_test_support import _chat
from tests.support.execution_layer_test_support import bind_test_execution_owner


ACTOR = "account-batch-isolated-viewer"


@pytest.fixture
def catalog(monkeypatch, tmp_path, request):
    _install_isolated_portal_access(monkeypatch)
    # Change the shared mapping itself: account adapters and many Lineage
    # modules bound it by name on import, earlier cases included.
    providers = provider_catalog.AGENT_PROVIDERS
    original = dict(providers)
    providers.clear()
    providers.update(codex=original["codex"], claude=replace(original["claude"], default_route="batch_native"))
    try:
        from tests.support.account_registration_test_support import register_codex
        register_codex(monkeypatch, tmp_path, names=("one", "two"))
        for entry in (
            {"id": "batch_native", "kind": "claude_code_subscription", "provider": "anthropic"},
            {"id": "batch_deepseek", "kind": "openai_compatible_chat", "provider": "deepseek"},
            {"id": "batch_api", "kind": "openai_compatible_chat", "provider": "openai"},
            {"id": "batch_disabled", "kind": "openai_compatible_chat", "provider": "openai", "enabled": False},
        ):
            if entry["kind"] == "claude_code_subscription":
                account_registrations.create_registration({"config": {"account_dir": str(tmp_path / "accounts" / entry["id"])}, "account_id": entry["id"], "provider": "claude", "kind": "subscription_login", "route_id": entry["id"]}, ACTOR)
            else:
                assert model_api_store.create_api(entry, ACTOR)
                account_registrations.create_registration({"account_id": entry["id"], "provider": "claude" if entry["provider"] == "deepseek" else "provider_api", "kind": "api_profile", "route_id": entry["id"] if entry["provider"] == "deepseek" else "", "config": {"api_id": entry["id"]}, "enabled": entry.get("enabled", True)}, ACTOR)
        # This fixture supplies account observations. Background polling would
        # also read the API catalog while a request measures its own reads.
        monkeypatch.setattr(AccountMonitor, "start", lambda self: None)
        bind_test_execution_owner(tmp_path, monkeypatch, request)
        yield
    finally:
        providers.clear()
        providers.update(original)


def populate(count, *, hidden=(), routes=None):
    ids = [f"resident_{index + 1:012x}" for index in range(count)]
    for private in (False, True):
        members = [rid for index, rid in enumerate(ids) if (index in hidden) == private]
        if not members:
            continue
        definition = _lineage_definition(f"lineage_{int(private) + 1:012x}", [])
        definition.update(created_by="account-batch-other" if private else ACTOR,
                          lineage_membership="personal" if private else "formal")
        lineage_aggregate.lineage_catalog_store().upsert(definition)
        publish_registered_lineage_members({**definition, "nodes": [{"id": rid} for rid in members]},
                                           definition["created_by"])
    store = resident_catalog.get_catalog().state_store
    data = AgentDataStore()
    for index, rid in enumerate(ids):
        if routes:
            record = store.resident_record(rid)
            backend, route = routes[index % len(routes)]
            record.update(backend=backend, backend_route_id=route)
            store.put_resident_record(rid, record, commit_configuration=True)
        data.display_chat_message(rid, _chat("account-input-" + rid, "user", "isolated fixture", author_id=ACTOR))
    return ids
