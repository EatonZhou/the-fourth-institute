"""Read budgets at the Resource instruction and permission-fact boundaries.

:module: resource.service
:design: decision_b6e74d78f7b6, decision_b820faf42218
"""
from contextvars import copy_context
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from management_common.resource.identity import ResourceTypeRegistry
from management_portal import permission_system
from management_portal.hatg.contracts import InstructionError
from management_portal.permission_system.access.portal_access_control import PortalAccessStore, get_portal_access_store
from management_portal.resources import isa, permission_facts_adapter, resource_views, tool_store
from management_portal.resources.access import ResourceAccessPolicy
from management_portal.resources.errors import ResourceServiceUnavailable
from tests.support.resource_registration_visibility_test_support import knowledge_service, _register
from tests.support.tool_resource_test_support import FIELDS, service


def test_knowledge_read_uses_one_current_index_row(knowledge_service, monkeypatch, record_property):
    service, index = knowledge_service
    rid = _register(service)["resource_id"]
    monkeypatch.setattr(isa, "_service", lambda: service)
    read = Mock(wraps=index.get_resource)
    monkeypatch.setattr(index, "get_resource", read)
    contexts = []
    granted = {rid}

    def permit(actor, instruction, parameter, ids):
        assert (instruction, parameter) == ("ResolveResource", "address")
        contexts.append(copy_context())
        return granted.intersection(ids) if actor == "test-actor" else set()

    monkeypatch.setattr(permission_system, "permitted_ids", permit)
    invocation = SimpleNamespace(caller="test-actor", argument={"address": rid}.get)
    result = isa.read_resource(invocation)
    assert "Isolated UTF-8 fixture" in result["text"]
    record_property("knowledge_index_reads", read.call_count)
    assert read.call_count == 1
    assert len(contexts) == 1
    granted.clear()
    with pytest.raises(InstructionError) as denied:
        isa.read_resource(invocation)
    assert denied.value.code == "instruction.not_found"
    with pytest.raises(KeyError):
        contexts[0].run(resource_views.knowledge_item, rid, service=service, actor="test-actor")
    granted.add(rid)
    monkeypatch.setattr(index.store, "adapter_has_snapshot", lambda name: False)
    with pytest.raises(ResourceServiceUnavailable) as failure:
        isa.read_resource(invocation)
    assert failure.value.retryable and failure.value.commit_state == "not_committed"


def test_knowledge_projection_keeps_custom_policy_checks(knowledge_service, monkeypatch):
    service, index = knowledge_service
    rid = _register(service)["resource_id"]
    read = Mock(wraps=index.get_resource)
    monkeypatch.setattr(index, "get_resource", read)

    class CustomPolicy(ResourceAccessPolicy):
        checked = False

        def authorize_read(self, value, *, actor):
            if self.checked:
                raise PermissionError("revoked")
            self.checked = True

    monkeypatch.setattr(service, "_access", CustomPolicy())
    with pytest.raises(PermissionError, match="revoked"):
        service.resolve(rid, actor="test-actor")
    assert read.call_count == 2


def test_search_uses_selected_type_and_current_page_access(knowledge_service, monkeypatch, record_property):
    service, index = knowledge_service
    rid = _register(service)["resource_id"]
    monkeypatch.setattr(isa, "_service", lambda: service)
    types = service.resource_types
    for kind in ("information", "tool", "device"):
        types.update(kind, True, actor="test-actor")
    declarations = Mock(wraps=ResourceTypeRegistry.declarations.fget)
    monkeypatch.setattr(ResourceTypeRegistry, "declarations", property(declarations))
    states = []
    read = types.store.rows

    def rows(*args):
        result = read(*args)
        states.append(set(result))
        return result

    monkeypatch.setattr(types.store, "rows", rows)
    permit = Mock(side_effect=[{rid}, {rid}, set()])
    monkeypatch.setattr(permission_system, "permitted_ids", permit)
    inv = SimpleNamespace(caller="test-actor", argument={"resource_type": "information"}.get)
    assert isa.search_resources(inv)["items"][0]["resource_id"] == rid
    record_property("search_declaration_copies", declarations.call_count)
    record_property("routing_states", sum(map(len, states)))
    assert declarations.call_count == 1
    assert states == [{"information"}]
    assert permit.call_count == 2
    assert isa.search_resources(inv)["total"] == 0
    types.update("information", False, actor="test-actor")
    monkeypatch.setattr(index.store, "adapter_has_snapshot", lambda name: False)
    assert isa.search_resources(inv)["total"] == 0
    types.update("information", True, actor="test-actor")
    with pytest.raises(ResourceServiceUnavailable):
        isa.search_resources(inv)
    assert service.query(actor="test-actor", resource_types=["unregistered"])["total"] == 0


def test_tool_batch_reads_current_registry_once(service, monkeypatch, record_property):
    ids = [service.register("tool", {**FIELDS, "title": f"Tool {i}"}, actor="alice")["resource_id"]
           for i in range(8)]
    missing = "tool_000000000000"
    expected = service.reference(ids[0], actor="alice")
    single = Mock(wraps=tool_store.get_tool)
    batch = Mock(wraps=tool_store.get_tools)
    monkeypatch.setattr(tool_store, "get_tool", single)
    monkeypatch.setattr(tool_store, "get_tools", batch)
    declarations = Mock(wraps=ResourceTypeRegistry.declarations.fget)
    monkeypatch.setattr(ResourceTypeRegistry, "declarations", property(declarations))
    permitted = Mock(return_value=set(ids[:-1]))
    monkeypatch.setattr(permission_system, "permitted_ids", permitted)
    addresses = [*ids, missing, ids[0], ids[0] + "/missing"]
    rows = service.references(addresses, actor="alice")["items"]
    assert [row["status"] for row in rows] == ["available"] * 7 + ["denied", "missing", "available", "missing"]
    assert rows[0]["reference"] == expected == rows[-2]["reference"]
    permitted.assert_called_once()
    assert permitted.call_args.args[:3] == ("alice", "ResolveResource", "address")
    assert set(permitted.call_args.args[3]) == set(ids) | {missing}
    record_property("tool_single_reads", single.call_count)
    record_property("tool_batch_reads", batch.call_count)
    record_property("tool_declaration_copies", declarations.call_count)
    assert (single.call_count, batch.call_count, declarations.call_count) == (0, 1, 1)

    permitted.return_value = set()
    assert service.references(ids[:2], actor="alice")["items"] == [{"status": "denied"}] * 2
    permitted.return_value = {ids[0]}
    tool_store.update_tool(ids[0], {"title": "Revised", "expected_version": "1"}, actor="alice")
    assert service.references(ids[:2], actor="alice")["items"][0]["reference"]["title"] == "Revised"
    assert single.call_count == 0
    batch.side_effect = RuntimeError("batch unavailable")
    updated, denied = service.references(ids[:2], actor="alice")["items"]
    assert updated["reference"]["title"] == "Revised"
    assert denied == {"status": "denied"}
    assert single.call_count == 2


def test_live_permission_categories_use_the_same_account_snapshot(monkeypatch, record_property):
    accounts = get_portal_access_store()
    accounts.upsert_user("reader", actor="CASE-A")
    index = SimpleNamespace(authorization_snapshot=Mock(side_effect=ResourceServiceUnavailable("warming")))
    service = SimpleNamespace(_collaboration=SimpleNamespace(list=lambda kind: []), _index=lambda: index)
    monkeypatch.setattr(permission_facts_adapter, "society", lambda: SimpleNamespace(live_resident_workspaces=dict))
    snapshots = Mock(wraps=PortalAccessStore.snapshot)
    monkeypatch.setattr(PortalAccessStore, "snapshot", lambda self, **options: snapshots(self, **options))
    records = permission_facts_adapter.live_permission_records(service)
    record_property("live_account_snapshots", snapshots.call_count)
    assert snapshots.call_count == 1
    assert records["users"]["reader"]["category"] == "member"
    assert "reader" not in records["stored_categories"]
    index.authorization_snapshot.assert_not_called()
    with pytest.raises(ResourceServiceUnavailable, match="warming"):
        records["index_snapshot"]()
    accounts.set_category("reader", "intern", actor="CASE-A")
    refreshed = permission_facts_adapter.live_permission_records(service)
    assert refreshed["users"]["reader"]["category"] == refreshed["stored_categories"]["reader"] == "intern"
    assert "reader" not in records["stored_categories"]
