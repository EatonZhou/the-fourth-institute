"""Actor-bound reference batching across Resource and Society sockets.

:module: resource.service
"""
from collections import Counter
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from management_portal.web import native_view_isa as isa, web_resources
from management_portal.resources import resource_favorites
from tests.support.resource_error_contract_test_support import resource_connection
from tests.support.folder_file_addresses_test_support import folders
from tests.core.society_service.test_society_service_process import lineage_process, _ResidentDomain


def invoke(**arguments):
    return isa.get_resource_reference(SimpleNamespace(arguments=arguments, caller="alice"))


@pytest.mark.parametrize("args", [{}, {"address": "a", "addresses": []}, {"addresses": "invalid"},
                                  {"addresses": None}, {"address": None}])
def test_invalid_shapes_do_not_read(args, monkeypatch):
    monkeypatch.setattr(web_resources, "get_resource_service", lambda: pytest.fail("unexpected RPC"))
    with pytest.raises(ValueError):
        invoke(**args)
    assert invoke(addresses=[]) == {"items": []}


def test_two_socket_batch_and_favorites(resource_connection, lineage_process, monkeypatch):
    service, resource_client = resource_connection
    society_client, _ = lineage_process
    calls = Counter()
    residents = [f"resident_{i:012x}" for i in range(24)]

    def reference(address, *, actor):
        assert actor == "alice"
        calls["item"] += 1
        if address == "private":
            raise PermissionError("private metadata")
        if address == "gone":
            raise KeyError(address)
        if address == "failed":
            raise RuntimeError("backend failure")
        return {"address": address, "resource_type": "resident", "resource_id": address, "url": "/fallback"}

    def identities(resident_ids, actor):
        assert actor == "alice" and resident_ids == residents
        calls["society_rpc"] += 1
        return {r: "lineage_0123456789ab" for r in resident_ids[:-1]}

    original = service.references

    def references(addresses, *, actor):
        calls["resource_rpc"] += 1
        return original(addresses, actor=actor)

    monkeypatch.setattr(service, "references", references)
    monkeypatch.setattr(service, "reference", reference)
    monkeypatch.setattr(_ResidentDomain, "resolve_resident_identities", staticmethod(identities), raising=False)
    monkeypatch.setattr(web_resources, "get_resource_service", lambda: resource_client)
    monkeypatch.setattr(web_resources.conversation_index_projection, "get_society_service", lambda: society_client)
    batch = [*residents, residents[0], "private", "gone", "failed", None]
    items = invoke(addresses=batch)["items"]
    assert len(items) == len(batch) and items[-4:] == [None] * 4
    assert items[0] == items[24] and items[23]["url"] == "/fallback"
    assert items[0]["url"] == "/lineage?lineage=lineage_0123456789ab&resident=" + residents[0]
    assert calls == {"resource_rpc": 1, "society_rpc": 1, "item": 27}

    calls.clear()
    monkeypatch.setattr(resource_favorites, "addresses", lambda actor: batch[:-1])
    favorites = isa.HANDLERS["ListResourceFavorites"](SimpleNamespace(caller="alice"))["items"]
    assert [row["address"] for row in favorites] == batch[:-1]
    assert favorites[-3:] == [{"address": a, "status": s} for a, s in
                              [("private", "denied"), ("gone", "missing"), ("failed", "unavailable")]]
    assert calls == {"resource_rpc": 1, "society_rpc": 1, "item": 27}


def test_favorites_chunks_at_100(monkeypatch):
    targets = [str(i) for i in range(201)]
    monkeypatch.setattr(resource_favorites, "addresses", lambda actor: targets)
    reader = Mock(side_effect=lambda chunk, actor: [{"status": "missing"} for _ in chunk])
    rows = resource_favorites.list_favorites("alice", reader)["items"]
    assert [r["address"] for r in rows] == targets
    assert [len(call.args[0]) for call in reader.call_args_list] == [100, 100, 1]


@pytest.fixture
def lineage_batch(folders):
    index = folders.service._index()
    index.internal_candidates.side_effect = lambda kind, ids: [index.get_resource(rid) for rid in ids]


def test_reference_payload_matches_resolver_and_protected_files(folders, monkeypatch, lineage_batch):
    from tests.support.folder_file_addresses_test_support import LINEAGE, RESIDENT
    monkeypatch.setattr(web_resources, "get_resource_service", lambda: folders.service)
    navigation = web_resources.conversation_index_projection
    url = "/lineage?lineage=" + LINEAGE + "&resident=" + RESIDENT
    monkeypatch.setattr(navigation, "resident_navigation_urls", lambda residents, actor: {RESIDENT: url})
    monkeypatch.setattr(navigation, "get_resident_navigation", lambda resident, actor: {"url": url})
    allowed = [RESIDENT, LINEAGE, RESIDENT + "/file/notes/plan.md"]
    denied = [RESIDENT + "/file/secrets/key.txt", RESIDENT + "/file/escape.md"]
    expected = [invoke(address=a) for a in allowed]
    assert invoke(addresses=allowed + denied)["items"] == expected + [None, None]


def test_bulk_navigation_applies_actor_grants_and_personal_scope(monkeypatch):
    from management_portal import permission_system
    from management_portal.society_service.resident import access, workspace_domain as domain

    records = [{"resident_id": str(i), "lineage_id": "lineage_0123456789ab", "personal_owner_id": "other" if i == 1 else "",
                "ready": i != 3} for i in range(5)]
    catalog = Mock()
    # Retired identities have no live owner row; the caller can still request their IDs.
    catalog.get_identity_records.return_value = [record for record in records if record["resident_id"] != "2"]
    monkeypatch.setattr(domain.resident_catalog, "get_catalog", lambda: catalog)
    monkeypatch.setattr(domain.resident_catalog, "registration_ready", lambda record: record["ready"])
    monkeypatch.setattr(access, "actor_can_manage_residents", lambda actor: actor == "alice")
    monkeypatch.setattr(access, "personal_access_reaches", lambda record, actor, operation: not record["personal_owner_id"])
    permission = Mock(return_value={"0", "1", "3"})
    monkeypatch.setattr(permission_system, "permitted_ids", permission)
    ids = [r["resident_id"] for r in records]
    assert domain.resolve_resident_identities(ids, "alice") == {"0": "lineage_0123456789ab"}
    permission.assert_called_once_with("alice", "GetResident", "resident_id", ["0", "1", "3", "4"])
    catalog.get_identity_records.assert_called_once_with(ids)
    catalog.get_identity_records.reset_mock()
    catalog.get_identity_records.side_effect = lambda batch: [records[0]] if '0' in batch else []
    assert domain.resolve_resident_identities([str(i) for i in range(1, 202)] + ['0'], 'alice') == {
        "0": "lineage_0123456789ab"}
    assert [len(c.args[0]) for c in catalog.get_identity_records.call_args_list] == [100, 100, 2]
    assert domain.resolve_resident_identities(ids, "") == {}


def test_navigation_outage_isolated_to_dependent_references(monkeypatch):
    from management_portal.society_service.errors import SocietyServiceUnavailable

    def rows(addresses, actor):
        return {"items": [{"status": "available", "reference": {
            "resource_type": a.split("_")[0], "resource_id": a, "url": "/fallback"}} for a in addresses]}

    ids = ["resident_000000000001", "resident_000000000002", "paper_000000000003"]
    monkeypatch.setattr(web_resources, "get_resource_service", lambda: SimpleNamespace(references=rows))
    projection = web_resources.conversation_index_projection
    monkeypatch.setattr(projection, "resident_navigation_urls", lambda residents, actor: {ids[0]: None})
    first, second, paper = invoke(addresses=ids)["items"]
    assert first is None and second["url"] == "/fallback" and paper["resource_id"] == ids[2]
    monkeypatch.setattr(projection, "resident_navigation_urls", Mock(side_effect=SocietyServiceUnavailable("offline")))
    assert invoke(addresses=ids)["items"] == [None, None, paper]


def test_socket_batch_rechecks_grants_between_calls(resource_connection, folders, monkeypatch, lineage_batch):
    from tests.support.folder_file_addresses_test_support import LINEAGE
    from management_portal import permission_system

    server_service, client = resource_connection
    # Serve the registered folder fixture through the same transport as Web.
    method = Mock(wraps=folders.service.references)
    monkeypatch.setattr(server_service, "references", method)
    monkeypatch.setattr(web_resources, "get_resource_service", lambda: client)
    actor_grants = {LINEAGE}
    checks = Mock(side_effect=lambda actor, instruction, parameter, ids:
                  actor_grants.intersection(ids) if actor == "alice" else set())
    monkeypatch.setattr(permission_system, "permitted_ids", checks)
    items = invoke(addresses=[LINEAGE] * 100)["items"]
    assert len(items) == 100 and all(item["resource_id"] == LINEAGE for item in items)
    assert method.call_count == 1
    checks.assert_called_once()
    actor, instruction, parameter, ids = checks.call_args.args
    assert (actor, instruction, parameter, list(ids)) == ("alice", "ResolveResource", "address", [LINEAGE])
    actor_grants.clear()
    assert invoke(addresses=[LINEAGE]) == {"items": [None]}
    assert checks.call_count == method.call_count == 2
    with pytest.raises(ValueError, match="100"):
        client.references([LINEAGE] * 101, actor="alice")


def test_long_references_keep_actor_order_and_missing_positions(monkeypatch):
    batches = []
    class Service:
        def references(self, addresses, actor):
            assert actor == 'alice'
            batches.append(len(addresses))
            return {'items': [{'reference': {'title': a}} if a else {} for a in addresses]}

    monkeypatch.setattr(web_resources, 'get_resource_service', Service)
    addresses = [str(i) for i in range(199)] + ['', '1']
    assert invoke(addresses=addresses)['items'] == [{'title': a} if a else None for a in addresses]
    assert batches == [100, 100, 1]


def test_visible_resident_records_preserve_order_and_grants_beyond_previous_limit(monkeypatch):
    from management_portal.society_service.resident import access

    ids = [f"resident_{i:012x}" for i in range(10001)]
    allowed, denied = "lineage_111111111111", "lineage_222222222222"
    batches = []

    def lookup(batch):
        batches.append(len(batch))
        return [{"resident_id": rid, "lineage_id": denied if rid == ids[500] else allowed}
                for rid in reversed(batch)]

    def grants(actor, lineages):
        assert actor == "alice" and allowed in lineages
        return [{"lineage_id": allowed}]

    monkeypatch.setattr(access, "get_portal_access_store", lambda: SimpleNamespace(is_service_actor=lambda a: a == "portal"))
    monkeypatch.setattr(access.resident_catalog, "get_catalog", lambda: SimpleNamespace(get_identity_records=lookup))
    monkeypatch.setattr(access.resident_catalog, "registration_ready", lambda record: True)
    monkeypatch.setattr(access.resident_lineage_host_port, "actor_lineage_access_records", grants)
    rows = access.visible_resident_records(ids + ids[:1], "alice", "portal")
    assert [row["resident_id"] for row in rows] == ids[:500] + ids[501:]
    assert batches == [500] * 20 + [1]
