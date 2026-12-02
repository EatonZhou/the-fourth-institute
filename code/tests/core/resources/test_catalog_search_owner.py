from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from management_portal.resources import catalog_search
from management_portal.resources.server import ResourceServiceServer
from management_portal.resources.service import ResourceService
from management_portal.resources.transport import ResourceServiceClient
from management_portal.web import native_knowledge_isa as web


@pytest.mark.parametrize(("name", "owner_method", "kind"), [
    ("ListCatalogSemanticSearches", "list_searches", None),
    ("StartCatalogSemanticSearch", "start_search", "created"),
    ("RefreshCatalogSemanticSearch", "refresh_search", "updated"),
    ("DeleteCatalogSemanticSearch", "delete_search", "deleted"),
])
def test_web_search_calls_owner_with_original_caller(monkeypatch, name, owner_method, kind):
    args = {"resource_scope": "knowledge", "search_id": "search_123456789abc"}
    inv = SimpleNamespace(name=name, arguments=args, caller="alice", argument=args.get)
    client = object.__new__(ResourceServiceClient)
    server = object.__new__(ResourceServiceServer)
    server.service = object.__new__(ResourceService)

    def exchange(method, params):
        return server.dispatch(method, params, actor=params.pop("actor"))

    monkeypatch.setattr(client, "_exchange", exchange)
    monkeypatch.setattr(web, "get_resource_service", lambda: client)
    notify = Mock()
    monkeypatch.setattr(web.web_resources, "_notify_resource_index", notify)
    monkeypatch.setattr(catalog_search.permission_system, "allows", lambda actor, op, payload: actor == "alice" and op == name)
    operation = Mock(return_value=args)
    monkeypatch.setattr(catalog_search.jobs, owner_method, operation)
    assert web.HANDLERS[name](inv) == args
    operation.assert_called_once_with("knowledge", *([args] if kind else []), "alice")
    if kind:
        notify.assert_called_once_with(resource_id=args["search_id"], resource_type="search", kind=kind)
    else:
        notify.assert_not_called()
    if name in web.REPLAY_VIEWS:
        lookup = Mock(return_value={"search_id": args["search_id"]})
        monkeypatch.setattr(catalog_search.jobs, "get_search", lookup)
        assert web.REPLAY_VIEWS[name](inv, args) == lookup.return_value
        lookup.assert_called_once_with("knowledge", args["search_id"], "alice")
        operation.assert_called_once()
    with pytest.raises(PermissionError):
        client.catalog_search(name, args, actor="bob")


def test_private_web_projection_requires_service_assertion():
    server = object.__new__(ResourceServiceServer)
    for method in ("resource.disk_workspace_paths", "resource.personal_entry_candidates"):
        with pytest.raises(PermissionError):
            server.authenticate(method, {}, None)
        with pytest.raises(PermissionError):
            server.dispatch(method, {}, actor="alice")


def test_signed_socket_passes_catalog_actor_and_private_projections(tmp_path, monkeypatch):
    from threading import Thread
    from management_portal.resources.config import resource_rpc_signing_key_file
    from management_portal.resources.rpc_auth import load_rpc_signing_key
    from tests.support.resource_service_process_test_support import FakePublisher, FakeResourceService

    path = tmp_path / "resources.sock"
    load_rpc_signing_key(required=True, create=True, path=resource_rpc_signing_key_file(socket_path=path))
    service = FakeResourceService()
    service._collaboration = Mock()
    service._collaboration.resident_descriptors.return_value = {
        "resident_123456789abc": {"title": "Entry", "attributes": {"personal_owner_id": "alice"}},
    }
    monkeypatch.setattr(catalog_search.permission_system, "allows", lambda actor, *_: actor == "alice")
    monkeypatch.setattr(catalog_search.jobs, "search_view", lambda search_id, *, actor, surfaces: {
        "id": search_id, "actor": actor,
    })
    with ResourceServiceServer(path, service=service, publisher=FakePublisher()) as server:
        client = ResourceServiceClient(path, timeout=2)
        for request in (
            lambda: client.catalog_search("GetKnowledgeIndex", {"semantic": "search1"}, actor="alice"),
            lambda: client.personal_entry_candidates(["resident_123456789abc"]),
        ):
            thread = Thread(target=server.handle_request)
            thread.start()
            try:
                result = request()
            finally:
                thread.join(3)
            if "actor" in result:
                assert result == {"id": "search1", "actor": "alice"}
            else:
                assert result == {"resident_123456789abc": {"title": "Entry", "owner": "alice"}}


def test_graph_and_article_page_read_on_owner_with_viewer(monkeypatch):
    from knowledge_board_lan import knowledge_backend
    from management_portal.resources import resource_views

    service = ResourceService(index_provider=Mock())
    root = "article_123456789abc"
    inv = SimpleNamespace(caller="alice", argument={"kb_id": root}.get)
    monkeypatch.setattr(web, "get_resource_service", lambda: service)
    check = Mock()
    monkeypatch.setattr(service, "get", check)
    item = Mock(return_value={"kb_id": root, "type": "article", "path": "/private"})
    monkeypatch.setattr(knowledge_backend, "resolve_item_record", item)
    assert "path" not in web.item(inv)
    item.assert_called_once_with(root, active_only=False, actor="alice")
    graph = Mock(return_value={"nodes": [], "edges": []})
    monkeypatch.setattr(knowledge_backend, "build_item_graph", graph)
    assert web.graph(inv) == resource_views.filter_resource_graph(graph.return_value, "alice", service)
    graph.assert_called_once_with(root, actor="alice")
    check.assert_called_with(root, actor="alice")
    check.side_effect = PermissionError
    with pytest.raises(PermissionError):
        web.item(inv)
    with pytest.raises(PermissionError):
        web.graph(inv)
    item.assert_called_once()
    graph.assert_called_once()
