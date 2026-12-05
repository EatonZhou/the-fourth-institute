"""Workspace history seen by Society readers, including a reader in the writer's transaction."""
from socketserver import BaseServer
from threading import Thread
from unittest.mock import Mock

import pytest

from management_common.state import deletions
from management_portal.resources.collaboration_registry import CollaborationDescriptorStore
from management_portal.resources.server import ResourceServiceServer
from management_portal.resources.service import ResourceService
from management_portal.resources.transport import ResourceServiceClient
from management_portal.resources.workspace.store import get_workspace_store
from management_portal.society_service import resource_client
from management_portal.society_service.resident.workspace_registration import ensure_workspaces
from tests.support.runtime_configuration_support import configure_runtime


WID = "workspace_bbbb00000001"
UNKNOWN = "workspace_bbbb00000002"
OWNER = "resident_bbbb00000001"
WHEN = "2026-03-04T12:00:00Z"


def test_society_workspace_paths_across_retirement_commit(tmp_path, monkeypatch):
    configure_runtime(signing_key_path=tmp_path / "signing.key", component="resource")
    path = str(tmp_path / "files")
    store = get_workspace_store()
    store.ensure(WID, path, title="Files", owner_id=OWNER, registrant="reader")
    service = ResourceService()
    server = ResourceServiceServer(tmp_path / "socket", service=service, publisher=Mock())
    thread = Thread(target=BaseServer.serve_forever, args=(server, 0.01))
    thread.start()
    try:
        client = ResourceServiceClient(server.socket_path)
        monkeypatch.setattr(resource_client, "get_resource_service", lambda: client)
        live = client.workspace_rows([WID, WID, UNKNOWN], include_deleted=True)
        assert live == service.workspace_rows([WID])
        assert set(live) == {WID}
        assert "deleted_at" not in live[WID] and "status" not in live[WID] and live[WID]["created_by"] == "reader"

        with store.database.transaction() as connection:
            # Stage exactly the two committed facts whose visibility the reader promises.
            old = connection.execute(f"DELETE FROM {store.table} WHERE workspace_id=%s RETURNING title,owner_id",
                                     (WID,)).fetchone()
            deletions.record(connection, "workspace", WID, cause="test-workspace-retirement",
                             title=old["title"], owner_id=old["owner_id"], deleted_at=WHEN, deleted_by="actor")
            assert resource_client.workspace_paths_many([WID], include_deleted=True, connection=connection) == {WID: ""}
            assert resource_client.workspace_paths_many([WID]) == {WID: path}
            assert WID not in store.descriptors([WID], connection=connection)
            record = {"resident_id": OWNER, "owned_workspace_id": WID, "owned_workspace":
                      {"workspace_id": WID, "path": ""}, "workspace_bindings": []}
            ensure_workspaces(record, connection=connection)
            with pytest.raises(ValueError, match="matching Workspace deletion record"):
                ensure_workspaces({**record, "resident_id": "resident_bbbb00000002"},
                                  connection=connection)
            with pytest.raises(PermissionError, match="deleted identity"):
                ensure_workspaces({**record, "owned_workspace": {"workspace_id": WID, "path": path}},
                                  connection=connection)

        historical = client.workspace_rows([WID, UNKNOWN], include_deleted=True)
        assert historical == service.workspace_rows([WID], include_deleted=True)
        assert set(historical) == {WID}
        row = historical[WID]
        assert (row["title"], row["owner_id"], row["kind"]) == ("Files", OWNER, "workspace")
        assert (row["resource_id"], row["deleted_at"], row["deleted_by"]) == (WID, WHEN, "actor")
        assert "path" not in row and "status" not in row
        assert client.workspace_rows([WID]) == {}
        assert client.workspace_ancestors(path) == []
        with pytest.raises(KeyError):
            CollaborationDescriptorStore().get(WID)
        with pytest.raises(KeyError, match="Missing or deleted Workspace"):
            resource_client.workspace_paths_many([WID])
        with pytest.raises(KeyError, match="registration does not exist"):
            resource_client.workspace_paths_many([WID, UNKNOWN], include_deleted=True)
        assert resource_client.workspace_paths_many([WID], include_deleted=True) == {WID: ""}
        with pytest.raises(PermissionError):
            server.authenticate("resource.society.workspace_rows", {"actor": "society-service"}, None)
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_undated_marker_is_a_deletion_and_rollback_leaves_registration_unknown():
    store = get_workspace_store()
    with pytest.raises(RuntimeError, match="rollback"):
        with store.database.transaction() as connection:
            connection.execute(f"INSERT INTO {deletions.table()}(kind,resource_id,cause) VALUES ('workspace',%s,'legacy')",
                               (WID,))
            row = store.rows([WID], include_deleted=True, connection=connection)[WID]
            assert row["deleted_at"] is None and row["kind"] == "workspace" and "path" not in row
            assert WID not in store.descriptors([WID], connection=connection)
            assert resource_client.workspace_paths_many([WID], connection=connection, include_deleted=True) == {WID: ""}
            raise RuntimeError("rollback")
    assert store.rows([WID], include_deleted=True) == {}
