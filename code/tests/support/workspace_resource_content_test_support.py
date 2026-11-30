"""Shared test fixtures for workspace resource content."""

from tests.support.runtime_configuration_support import configure_runtime
from pathlib import Path
import copy
import threading
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from unittest import mock
import pytest
from management_portal.web import serve_management_portal as portal
from management_portal.web import http_auth, web_resources
from management_portal.resources import ResourceService
from management_portal.resources.collaboration_registry import COLLABORATION_DESCRIPTOR_SCHEMA, CollaborationDescriptorStore
from management_portal.resources.providers import install_resolvers
from management_portal.resources.registration import ResourceRegistrationStore
from management_portal.resources.server import ResourceServiceServer
from management_portal.resources.transport import ResourceServiceClient


WORKSPACE = "workspace_0123456789ab"


RESIDENT = "resident_0123456789ab"


ADDRESS = WORKSPACE + "/file/sample/plans/设计 plan.md"


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    file = root / "sample/plans/设计 plan.md"
    file.parent.mkdir(parents=True)
    file.write_text("# Verified report\n", encoding="utf-8")
    descriptors = CollaborationDescriptorStore()
    descriptor = {
        "schema": COLLABORATION_DESCRIPTOR_SCHEMA, "resource_id": WORKSPACE,
        "title": "Fixture Workspace", "status": "active", "attributes": {"path": str(root)},
    }
    from management_portal.resources.workspace.store import get_workspace_store
    get_workspace_store().ensure(WORKSPACE, str(root), title="Fixture Workspace")
    record = {
        "resource_id": WORKSPACE, "resource_type": "workspace", "title": "Fixture Workspace",
        "source": {}, "facets": ["workspace", "collaboration"],
        "attributes": {"path": str(root), "status": "active"}, "url": "/r/" + WORKSPACE,
    }
    index = mock.Mock()
    index.indexed_types.return_value = frozenset({"workspace"})
    index.has_indexed_type.side_effect = lambda kind: kind == "workspace"
    index.get_resource.side_effect = lambda *_args, **_kwargs: copy.deepcopy(record)
    service = ResourceService(
        index_provider=index,  collaboration_store=descriptors,
        registration_store=ResourceRegistrationStore(),
        resolver_loader=install_resolvers,
    )
    # The permission system is on; alice and RESIDENT reach contributor on the Workspace.
    from management_portal import permission_system
    grants = {("alice", WORKSPACE): "@contributor", (RESIDENT, WORKSPACE): "@contributor"}
    # The default A tree nests @viewer under @contributor under @admin, and maps
    # file reads (ReadResource, ResolveResource) to @viewer and writes (UpdateWorkspaceFile) to @contributor.
    covering = {"@viewer": {"@viewer", "@contributor", "@admin"}, "@contributor": {"@contributor", "@admin"}}
    needs = {"ReadResource": "@viewer", "ResolveResource": "@viewer", "UpdateWorkspaceFile": "@contributor"}

    class Granted:
        """The permission system answering by the A nodes this case grants on the object holding the file."""

        def permitted(self, actor, instruction, parameter, resource_ids, *, batch):
            for item in resource_ids:
                yield item, grants.get((actor, item)) in covering[needs[instruction]]

        def readable_ids(self, instruction, parameter, identifiers, *, actor, entry="web"):
            return {item for item, allowed in self.permitted(actor, instruction, parameter, identifiers, batch=0) if allowed}

    monkeypatch.setattr(permission_system, "configured_mode", lambda: permission_system.PAR)
    monkeypatch.setattr(permission_system, "_IMPLEMENTATION", Granted())
    return SimpleNamespace(service=service, root=root, file=file, record=record, descriptors=descriptors, descriptor=descriptor,
                           grants=grants)


@pytest.fixture
def resource_http(workspace, tmp_path, monkeypatch):
    key = tmp_path / "test-rpc.key"
    key.write_bytes(b"isolated-workspace-content-test-signing-key")
    key.chmod(0o600)
    configure_runtime(component='resource' if str('1') == '1' else '')
    configure_runtime(signing_key_path=Path(str(key)))
    monkeypatch.setattr(workspace.service, "status", lambda: {"resource_count": 1})
    rpc = ResourceServiceServer(tmp_path / "resource.sock", service=workspace.service, publisher=mock.Mock())
    worker = threading.Thread(target=rpc.serve_forever, daemon=True)
    worker.start()
    assert rpc.started.wait(2)
    client = ResourceServiceClient(rpc.socket_path, timeout=2)
    monkeypatch.setattr(portal, "get_resource_service", lambda: client)
    monkeypatch.setattr(web_resources, "get_resource_service", lambda: client)
    monkeypatch.setattr(http_auth, "_check_session", lambda _handler: True)
    monkeypatch.setattr(http_auth, "_get_session_username", lambda _handler: "alice")
    http = ThreadingHTTPServer(("127.0.0.1", 0), portal.Handler)
    browser = threading.Thread(target=http.serve_forever, daemon=True)
    browser.start()
    try:
        yield f"http://127.0.0.1:{http.server_port}", client
    finally:
        http.shutdown()
        http.server_close()
        browser.join(2)
        rpc.shutdown()
        rpc.server_close()
        worker.join(2)
