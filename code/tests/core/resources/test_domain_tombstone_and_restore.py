"""Deletion replay and terminal retained identity (decision_b820faf42218).

:module: spec.design-governance
"""
from __future__ import annotations
from tests.support.domain_tombstone_and_restore_test_support import L, R, T0, T1, T2, W, descriptor, live_lineage_projection, projection
from tests.support.runtime_configuration_support import configure_runtime

from tests.support.directory_fixture_support import directory_owners  # noqa: F401

import pytest
from tests.support.historical_identity_test_support import _record
from tests.support.historical_identity_test_support import deleted_identity

from management_portal.society_service import resource_client
from tests.support.resident_execution_test_support import resident_record  # noqa: F401







@pytest.mark.parametrize('rid', [R, L])
@pytest.mark.parametrize('time', [T0, T1, T2])
@pytest.mark.parametrize('retired', [False, True])
def test_deletion_descriptor_cannot_change_live_or_retired_identity(projection, rid, time, retired):
    """Reject legacy events before writing any part of a mixed bundle."""
    from management_common.state import deletions
    from tests.support.canonical_domain_fixture import canonical_projection

    original = canonical_projection(rid, title='Committed', updated_at=T1)
    projection.service.sync_collaboration_resources([original], domain_identity='society-service')
    live = live_lineage_projection('lineage_777777777777')
    projection.descriptors.put({**original['descriptor'], 'title': 'Independent title'})
    if retired:
        with projection.registry.database.transaction() as connection:
            deletions.record(connection, rid.partition('_')[0], rid, cause='retirement', deleted_by='owner')
    collections = ('resident', 'lineage', 'domain_live_sources')
    before = {name: projection.registry.documents(name) for name in collections}
    projection.permissions.reset_mock()
    for event in (descriptor(rid, deleted=True, time=time),
                  {**original['descriptor'], 'attributes': {'status': 'deleted'}, 'relations': []}):
        with pytest.raises(ValueError):
            projection.service.sync_collaboration_resources([live, {'descriptor': event}],
                                                           domain_identity='society-service')
    assert {name: projection.registry.documents(name) for name in collections} == before
    projection.permissions.assert_not_called()
    if retired:
        with pytest.raises(KeyError):
            projection.descriptors.get(rid)
    else:
        assert projection.descriptors.get(rid)['title'] == 'Independent title'


def test_deleted_bundle_does_not_claim_workspace_ownership_from_path():
    """Resident 删除投影不根据路径宣称 Workspace 所有权

    :design: decision_b820faf42218
    :design-point:
    """
    record = {'resident_id': R, 'lineage_id': L, 'deleted_at': T1, 'updated_at': T1,
              'workspace_bindings': [{'workspace_id': W, 'path': f'/other/residents/{R}/workspace', 'purpose': ''}]}
    assert [item['descriptor']['resource_id'] for item in resource_client._resident_resource_bundle_projections(record)] == [R]


def test_projection_rpc_requires_signed_service_identity_even_when_auth_optional(tmp_path, monkeypatch):
    """投影远程调用即使认证可选也要求签名服务身份

    :design: decision_b820faf42218
    :design-point:
    """
    from management_portal.resources.server import ResourceServiceServer
    from management_portal.resources.rpc_auth import load_rpc_signing_key, sign_rpc_auth
    from management_portal.resources.config import resource_rpc_signing_key_file
    from tests.support.resource_service_process_test_support import FakeResourceService
    configure_runtime(component='resource' if str('0') == '1' else '')
    socket = tmp_path / 'projection.sock'
    key = load_rpc_signing_key(required=True, create=True, path=resource_rpc_signing_key_file(socket_path=socket))
    server = ResourceServiceServer(socket, service=FakeResourceService(), publisher=object())
    method = 'resource.collaboration.sync-many'
    params = {'resources': [{'descriptor': {'resource_id': R}}]}
    try:
        for extra in ({}, {'trusted': True}, {'actor': 'society-service'}, {'owner_ids': ['CASE-A']}):
            with pytest.raises(PermissionError):
                server.authenticate(method, {**params, **extra}, None)
        for actor in ('CASE-A', R, 'resource-service'):
            auth = sign_rpc_auth(key, method, params, actor=actor)
            authenticated = server.authenticate(method, dict(params), auth)
            with pytest.raises(PermissionError, match='authenticated SocietyService'):
                server.dispatch(method, params, actor=authenticated)
        auth = sign_rpc_auth(key, method, params, actor='society-service')
        actor = server.authenticate(method, dict(params), auth)
        assert server.dispatch(method, params, actor=actor)['resources'] == [{'resource_id': R}]
        extra = {**params, 'trusted': True}
        with pytest.raises(ValueError, match='Unexpected'):
            identity = server.authenticate(method, extra, sign_rpc_auth(key, method, extra, actor='society-service'))
            server.dispatch(method, extra, actor=identity)
        with pytest.raises(PermissionError, match='replayed'):
            server.authenticate(method, dict(params), auth)
        forged = {**params, 'actor': 'society-service'}
        with pytest.raises(PermissionError, match='assertion'):
            server.authenticate(method, forged, sign_rpc_auth(key, method, forged, actor='CASE-A'))
    finally:
        server.server_close()


def test_workspace_lifecycle_cannot_be_changed_by_resident_projection(projection, tmp_path):
    """Resident 投影不能改变 Workspace 的生命周期

    :module: resident.identity"""
    from management_portal.resources.workspace.store import get_workspace_store
    workspaces = get_workspace_store()
    workspaces.ensure(W, str(tmp_path / 'shared'))
    before = workspaces.rows([W])
    with pytest.raises(ValueError, match='Workspace store'):
        projection.service.sync_collaboration_resources([
            {'descriptor': {'resource_id': W, 'title': 'Replacement'}}])
    assert workspaces.rows([W]) == before
    projection.permissions.assert_not_called()


@pytest.mark.parametrize('principal', ['CASE-A', R])
def test_socket_domain_projection_uses_service_identity(tmp_path, monkeypatch, principal):
    """套接字领域投影只接受 SocietyService 的服务身份签名

    :importance: P1
    :design: decision_b6e74d78f7b6
    :design: decision_96a887d83e8a
    :design-point:
    """
    import json
    import socket
    import threading
    import time
    from management_portal.resources.config import resource_rpc_signing_key_file
    from management_portal.resources.rpc_auth import load_rpc_signing_key, sign_rpc_auth
    from management_portal.resources.server import ResourceServiceServer
    from management_portal.resources.transport import ResourceServiceClient
    from tests.support.resource_service_process_test_support import FakeResourceService, FakePublisher

    class ScopedService(FakeResourceService):
        def sync_collaboration_resource(self, descriptor, *, domain_identity=''):
            return self.sync_collaboration_resources(
                [{'descriptor': descriptor}], domain_identity=domain_identity)

    configure_runtime(component='resource' if str('0') == '1' else '')
    path = tmp_path / 'scoped-projection.sock'
    key = load_rpc_signing_key(required=True, create=True,
                               path=resource_rpc_signing_key_file(socket_path=path))
    server = ResourceServiceServer(path, service=ScopedService(), publisher=FakePublisher())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    assert server.started.wait(1)
    client = ResourceServiceClient(path, timeout=2)
    payload = {'descriptor': {'resource_id': R, 'title': 'Current'}}

    def exchange(method, params, auth=None):
        with socket.socket(socket.AF_UNIX) as connection:
            connection.connect(str(path))
            with connection.makefile('rwb') as stream:
                stream.write(json.dumps({'id': 'regression', 'method': method,
                                         'params': params, 'auth': auth}).encode() + b'\n')
                stream.flush()
                return json.loads(stream.readline())

    try:
        assert client.sync_collaboration_resource(**payload)['resources'] == [{'resource_id': R}]
        assert client.sync_collaboration_resources([payload])['resources'] == [{'resource_id': R}]
        assert client._exchange('resource.query', {'actor': principal})['actor'] == principal
        method = 'resource.collaboration.sync-many'
        params = {'resources': [payload]}
        # Exercise failure responses through the real client as well as the
        # raw envelope cases that its normal API intentionally cannot emit.
        unsigned = ResourceServiceClient(path, timeout=2)
        unsigned._rpc_signing_key = None
        unsigned._rpc_signing_key_path = tmp_path / 'absent-signing-key'
        with pytest.raises(PermissionError):
            unsigned.sync_collaboration_resources([payload])
        wrong_key = ResourceServiceClient(path, timeout=2)
        wrong_key._rpc_signing_key = b'wrong signing key' * 2
        with pytest.raises(PermissionError):
            wrong_key.sync_collaboration_resources([payload])
        with pytest.raises(PermissionError):
            client._exchange(method, {**params, 'actor': principal})
        rejected = [
            (params, None),
            ({**params, 'actor': 'society-service'}, None),
            (params, sign_rpc_auth(b'wrong signing key' * 2, method, params, actor='society-service')),
            (params, sign_rpc_auth(key, method, params, actor=principal)),
        ]
        forged = {**params, 'actor': 'society-service'}
        rejected.append((forged, sign_rpc_auth(key, method, forged, actor=principal)))
        for request_params, auth in rejected:
            response = exchange(method, request_params, auth)
            assert not response['ok'], response
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)


@pytest.mark.usefixtures("directory_owners")
def test_deleted_identity_is_terminal_and_preserves_known_business_fields():
    """已删除身份不可更新或恢复且保留删除时的字段

    :module: resident.identity"""
    from management_portal.society_service.state_store import LineageDataStore
    state = LineageDataStore()
    before = deleted_identity(state, {'resident_id': R, 'lineage_id': L,
        'title': 'Known Historical Title'}, deleted_at=T1)
    assert not state.all_residents()
    assert before['title'] == 'Known Historical Title'
    with pytest.raises(PermissionError, match='Cannot write or inherit from deleted identity'):
        state.put_resident_record(R, {**_record(R, lineage_id=L), 'title': 'revived'})
    assert state.resident_record(R, include_deleted=True) == before
    assert state.resident_deletion(R) == before
    assert 'record' not in before and 'record_json' not in before


@pytest.mark.usefixtures("directory_owners")
def test_deleted_identity_keeps_unknown_business_fields_absent():
    """已删除身份保持未知业务字段缺失

    :module: resident.identity"""
    from management_portal.society_service.state_store import LineageDataStore
    state = LineageDataStore()
    historical = deleted_identity(state, {'resident_id': R, 'lineage_id': L}, deleted_at=T1)
    assert 'owner_ids' not in historical
    assert historical['deleted_at'] == T1 and historical['deleted_by'] == 'CASE-A'


@pytest.mark.parametrize('rid', [R, L])
def test_repeated_deletion_keeps_original_receipt_and_hides_descriptor(projection, rid):
    from management_common.state import deletions

    store = projection.descriptors
    saved = store.put({'resource_id': rid, 'title': 'before deletion', 'updated_at': T0})
    kind = rid.partition('_')[0]
    with projection.registry.database.transaction() as conn:
        assert deletions.record(conn, kind, rid, cause='retired', deleted_by='owner')
        first = deletions.get(conn, kind, rid)
        assert not deletions.record(conn, kind, rid, cause='retry', deleted_by='another')
        assert deletions.get(conn, kind, rid) == first
    assert projection.registry.get(kind, rid) == saved
    with pytest.raises(KeyError):
        store.get(rid)
    with pytest.raises(PermissionError):
        store.put({**saved, 'title': 'late write'})


def test_mixed_bundle_keeps_live_descriptor_and_shared_workspace(projection, tmp_path):
    from management_portal.resources.workspace.store import get_workspace_store

    workspaces = get_workspace_store()
    workspaces.ensure(W, str(tmp_path / 'shared'))
    before = workspaces.rows([W])
    live = live_lineage_projection(L)
    projection.service.sync_collaboration_resources([live], domain_identity='society-service')
    saved = projection.descriptors.get(L)
    with pytest.raises(ValueError, match='unsupported collaboration descriptor fields'):
        projection.service.sync_collaboration_resources(
            [live, {'descriptor': {'resource_id': R, 'deleted_at': T1}}], domain_identity='society-service')
    assert projection.descriptors.get(L) == saved
    assert workspaces.rows([W]) == before


@pytest.mark.usefixtures("directory_owners")
def test_publication_retry_after_deletion_finishes_without_resending(monkeypatch):
    from unittest.mock import Mock
    from management_portal.society_service.resident import resource_projection
    from management_portal.society_service.state_store import get_lineage_data_store
    from tests.support import society_publication_test_support as pub
    from tests.support.canonical_domain_fixture import canonical_projection

    canonical_projection(R, lineage_id=L, updated_at=T0)
    store = get_lineage_data_store()
    store.enqueue_resident_resource_projection(R, store.resident_record(R))
    job, = pub.active(pub.tasks.PROJECTION, R)
    monkeypatch.setattr(resource_projection.catalog, 'ensure_resident_agent', lambda record: None)
    client = Mock()
    client.sync_resident_resource_bundles.side_effect = RuntimeError('unavailable')
    publish = resource_projection.ResidentResourcePublisher(store, client).publish
    with pytest.raises(RuntimeError, match='unavailable'):
        pub.attempt(pub.tasks.PROJECTION, job['task_id'], publish)
    pending, = pub.active(pub.tasks.PROJECTION, R)
    assert pending['task_id'] == job['task_id'] and pending['attempts'] == 1
    store.remove_residents([{'resident_id': R, 'deleted_at': T1, 'deleted_by': 'CASE-A'}])
    receipt = store.resident_deletion(R)
    pub.attempt(pub.tasks.PROJECTION, job['task_id'], publish)
    assert not pub.active(pub.tasks.PROJECTION, R)
    assert store.resident_deletion(R) == receipt and receipt['deleted_at'] == T1
    client.sync_resident_resource_bundles.assert_called_once()
