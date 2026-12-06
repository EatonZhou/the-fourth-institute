"""Workspace facts come from WorkspaceStore; descriptor writes and authenticated replay cannot change them.

:module: spec.design-governance
"""
from tests.support.runtime_configuration_support import configure_runtime, configure_service_mode, configure_socket, configure_option
from management_common.runtime_configuration import configuration
from pathlib import Path
import copy
import threading
from types import SimpleNamespace

import pytest

from management_portal.resources.collaboration_registry import descriptor_resource_record
from management_portal.resources.workspace.store import get_workspace_store
from management_portal.resources.providers.workspace import _resolve
from management_portal.resources.transport import ResourceServiceClient
from management_portal.resources.server import ResourceServiceServer
from management_portal.resources.config import resource_rpc_signing_key_file
from management_portal.resources.rpc_auth import load_rpc_signing_key
from management_portal.workbench.integration.resource_index_backend import IndexStore
from tests.support.domain_deletion_replay_test_support import projection, descriptor, live_lineage_projection, R, L, W, T0, T1, T2


def workspace(path, *, time=T1, deleted=False):
    raw = descriptor(W, time=time, deleted=deleted)
    return {key: value for key, value in {**raw, 'attributes': {'path': path}}.items()
            if key not in ('status', 'deleted_at')}


def test_workspace_get_index_view_and_resolver_read_the_workspace_store(projection, tmp_path):
    """Workspace 的资源读取、索引视图与解析器都读 Workspace 存储且不带 owner_ids"""
    get_workspace_store().ensure(W, str(tmp_path / 'retained'))
    got = projection.service.get(W, actor='CASE-A')
    assert 'owner_ids' not in got['attributes']
    assert got['attributes']['path'] == str(tmp_path / 'retained')
    assert got['capabilities']['read']
    assert _resolve(projection.service, W, actor='CASE-A')['exists']
    index = object.__new__(IndexStore)

    row = descriptor_resource_record(workspace(str(tmp_path / "retained")))
    assert 'owner_ids' not in index._record_with_current_facts(row, 'CASE-A')['attributes']
    with pytest.raises(KeyError, match='workspace'):
        projection.registry.get('workspace', W)


def test_workspace_descriptor_writes_and_replay_cannot_modify_typed_authority(projection, tmp_path):
    """协作描述的写入或重放都不能修改 Workspace 存储中的记录"""
    store = get_workspace_store()
    store.ensure(W, str(tmp_path / 'retained'), title='Independent title')
    before = store.rows([W])
    payload = {'descriptor': workspace(str(tmp_path / "retained"))}
    with pytest.raises(ValueError, match='WorkspaceStore'):
        projection.descriptors.put(workspace(str(tmp_path / "retained")))
    for _ in range(2):
        with pytest.raises(ValueError, match='Workspace store'):
            projection.service.sync_collaboration_resources([payload], domain_identity='society-service')
    assert store.rows([W]) == before
    assert projection.descriptors.get(W)['title'] == 'Independent title'
    with pytest.raises(KeyError, match='workspace'):
        projection.registry.get('workspace', W)


@pytest.mark.parametrize('deleted', [False, True])
def test_workspace_projection_rejects_mixed_batch_before_live_bridge(projection, deleted, tmp_path):
    """含 Workspace 描述的混合投影批次整批被拒，其中的 Lineage 部分也不写入"""
    store = get_workspace_store()
    store.ensure(W, str(tmp_path / 'retained'))
    if deleted:
        store.database.write(lambda conn: store.mark_deleted(W, deleted_at=T2, deleted_by='test', connection=conn))
    # The live half must be valid so rejection exercises Workspace ownership.
    live = live_lineage_projection(L)
    workspace_before = store.rows([W], include_deleted=True)
    with pytest.raises(ValueError, match='Workspace store'):
        projection.service.sync_collaboration_resources([
            live,
            {'descriptor': workspace(str(tmp_path / "retained"))},
        ])
    assert projection.registry.get('lineage', L) is None
    assert store.rows([W], include_deleted=True) == workspace_before
    projection.permissions.assert_not_called()


def test_real_signed_socket_reads_typed_workspace_and_rejects_projection_writes(projection, tmp_path, monkeypatch):
    """经签名 socket 可读取 Workspace 存储中的记录，投影写入和签名错误的请求被拒绝"""
    from tests.support.resource_service_process_test_support import FakePublisher
    configure_runtime(component='resource' if str('0') == '1' else '')
    get_workspace_store().ensure(W, str(tmp_path / 'retained'))
    path = tmp_path / 'workspace.sock'
    key = load_rpc_signing_key(required=True, create=True, path=resource_rpc_signing_key_file(socket_path=path))
    server = ResourceServiceServer(path, service=projection.service, publisher=FakePublisher())
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    assert server.started.wait(2)
    try:
        client = ResourceServiceClient(path, timeout=2)
        payload = {'descriptor': workspace(str(tmp_path / "retained"))}
        with pytest.raises(ValueError, match='Workspace store'):
            client.sync_collaboration_resources([payload])
        assert client.get(W, actor='CASE-A')['attributes']['path'] == str(tmp_path / 'retained')
        wrong = ResourceServiceClient(path, timeout=2)
        wrong._rpc_signing_key = b'bad key'
        with pytest.raises(PermissionError): wrong.sync_collaboration_resources([payload])
    finally:
        server.shutdown(); server.server_close(); thread.join(3)
