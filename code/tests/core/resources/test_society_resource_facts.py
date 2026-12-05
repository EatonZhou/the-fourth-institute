"""Signed Society reads of committed Resource facts, and the local transaction boundary."""
from socketserver import BaseServer
from threading import Thread
from unittest.mock import Mock

import pytest

from management_portal.resources.creation import Creation
from management_portal.resources.errors import WorkspaceRetired
from management_portal.resources import project_registry
from management_portal.resources.server import ResourceServiceServer
from management_portal.resources.service import ResourceService
from management_portal.resources.transport import ResourceServiceClient
from management_portal.resources.workspace.store import get_workspace_store
from management_portal.society_service import resource_client
from tests.support.registry_support import write_projects
from tests.support.runtime_configuration_support import configure_runtime


def test_workspace_with_unknown_deletion_date_hides_retired_path(tmp_path, monkeypatch):
    from management_common.state import deletions
    from management_portal import resources
    from management_portal.society_service.business_fact_views import project_resources

    configure_runtime(signing_key_path=tmp_path / 'signing.key', component='resource')
    wid = 'workspace_bbbb00000003'
    with get_workspace_store().database.transaction() as conn:
        conn.execute(f"INSERT INTO {deletions.table()} (kind,resource_id,cause) VALUES ('workspace',%s,%s)",
                     (wid, 'historical-import'))
    server = ResourceServiceServer(tmp_path / 'socket', service=ResourceService(), publisher=Mock())
    thread = Thread(target=BaseServer.serve_forever, args=(server, 0.01))
    thread.start()
    try:
        client = ResourceServiceClient(server.socket_path)
        monkeypatch.setattr(resources, 'get_resource_service', lambda: client)
        record = {'resource_id': wid, 'resource_type': 'workspace', 'attributes': {'path': '/old'}}
        assert project_resources([record]) == []
        assert record['attributes'] == {'path': '/old'}
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_society_reads_owner_over_signed_socket(tmp_path, monkeypatch):
    configure_runtime(signing_key_path=tmp_path / 'signing.key', component='resource')
    wid = 'workspace_010203040506'
    lid = 'lineage_010203040506'
    rid = 'resident_010203040506'
    path = str(tmp_path / 'files')
    workspaces = get_workspace_store()
    workspaces.ensure(wid, path, title='Files')
    write_projects({'projects': [{'id': name, 'path': str(tmp_path / name)}
                                 for name in ('Example', 'Retired')]})
    receipt = {'project_id': 'Retired', 'deleted_by': 'alice', 'deleted_at': '2026-01-01T00:00:00Z'}
    with workspaces.database.transaction() as connection:
        with project_registry.deleting_project('Retired', connection=connection) as (_, retire):
            retire(receipt)
    service = ResourceService()
    service._collaboration.put({'resource_id': lid, 'title': 'Lineage', 'attributes': {'created_by': 'alice'}})
    with Creation(rid, actor='alice', payload={'lineage_id': lid}, operation_id='create').prepare([(tmp_path / 'new-resident', 'directory')]):
        pass

    server = ResourceServiceServer(tmp_path / 'socket', service=service, publisher=Mock())
    thread = Thread(target=BaseServer.serve_forever, args=(server, 0.01))
    thread.start()
    try:
        client = ResourceServiceClient(server.socket_path)
        monkeypatch.setattr(resource_client, 'get_resource_service', lambda: client)
        assert resource_client.workspace_paths_many([wid]) == {wid: path}
        assert client.workspace_ancestors(path + '/item') == [{'workspace_id': wid, 'path': path}]
        assert client.lineage_creator(lid) == 'alice'
        assert [r['id'] for r in client.registered_projects()] == ['Example']
        assert client.registered_projects('Example')[0]['id'] == 'Example'
        assert client.registered_projects('missing') == []
        assert client.project_deletion_receipt('Retired', 'bob') is None
        observed = client.project_deletion_receipt('Retired', 'alice')
        assert {key: observed[key] for key in receipt} == receipt
        assert observed['effects']['status'] == 'pending'
        observation = client.resident_creation_status(rid)
        assert observation['request'] == {'lineage_id': lid}
        assert observation['status']['completed'] is False

        selection = dict(creator='alice', operation_id='fresh', payload={}, workspace_ids=[wid], scope_id='')
        assert client.creation_workspace_dependencies(rid, **selection) == [wid]
        with workspaces.database.transaction() as conn:
            workspaces.mark_deleted(wid, deleted_at='2026-01-01T00:00:00Z', deleted_by='alice', connection=conn)
            assert resource_client.workspace_paths_many([wid], include_deleted=True, connection=conn) == {wid: ''}
            assert resource_client.workspace_paths_many([wid]) == {wid: path}
        assert resource_client.workspace_paths_many([wid], include_deleted=True) == {wid: ''}
        assert client.workspace_rows([wid], include_deleted=True)[wid]['deleted_at'] == '2026-01-01T00:00:00Z'
        with pytest.raises(WorkspaceRetired) as retired:
            client.creation_workspace_dependencies(rid, **selection)
        assert retired.value.details['action'] == 'reselect_workspace'
        with pytest.raises(KeyError):
            resource_client.workspace_paths_many([wid])

        with pytest.raises(PermissionError):
            client._exchange('resource.society.workspace_rows', {'workspace_ids': [wid], 'actor': 'alice'})
        with pytest.raises(PermissionError):
            server.authenticate('resource.society.workspace_rows', {'actor': 'society-service'}, None)
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_project_removal_and_receipt_rollback_together(tmp_path):
    from management_portal.society_service.state_store import get_lineage_data_store

    write_projects({'projects': [{'id': 'Pending', 'path': str(tmp_path / 'Pending')}]})
    with pytest.raises(RuntimeError, match='later registration failed'):
        with get_lineage_data_store().database.transaction() as connection:
            with project_registry.deleting_project('Pending', connection=connection) as (record, retire):
                retire({'project_id': record['id'], 'deleted_by': 'alice', 'deleted_at': '2026-01-01T00:00:00Z'})
            raise RuntimeError('later registration failed')
    assert project_registry.project('Pending')['id'] == 'Pending'
    assert ResourceService().project_deletion_receipt('Pending', 'alice') is None
