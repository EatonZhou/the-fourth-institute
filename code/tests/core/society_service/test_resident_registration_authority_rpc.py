"""Signed local Society RPC observes registration's real database owner.

:module: resident.identity
:importance: P1
"""
import socket
import pytest
from management_common.projection_receipts import CommittedProjectionError
from management_portal.society_service import resource_client
from management_portal.society_service.resident import catalog, domain
from management_portal.society_service.resident.resource_projection import ResidentResourceProjectionWorker
from management_portal.society_service.server import LineageReadProcessPool
from management_portal.society_service.transport import SocietyServiceClient
from tests.core.society_service.test_execution_society_rpc_boundary import _society_socket
from tests.support.runtime_configuration_support import configure_socket
from tests.support.isa_test_support import isolated_instruction_store  # noqa: F401
from tests.support.resident_registration_resource_ack_test_support import registration  # noqa: F401
from tests.support.resident_creation_test_support import _new_session_payload

_CONNECT = socket.socket.connect


def test_signed_rpc_cannot_admit_a_snapshot_promoted_pending_resident(registration, monkeypatch, tmp_path):
    publish = resource_client.sync_resident_resource_bundles
    def unavailable(*a, **kw):
        raise OSError('deliberate Resource outage')
    monkeypatch.setattr(resource_client, 'sync_resident_resource_bundles', unavailable)
    with pytest.raises(CommittedProjectionError) as failed:
        domain.register_resident(_new_session_payload('Owner RPC'), 'sample_admin')
    rid = failed.value.details['projection_failures'][0]['resident_id']
    store = catalog.get_catalog().state_store
    pending = store.resident_record(rid)
    store.put_resident_record(rid, {**pending, 'registration_state': 'ready'})
    monkeypatch.setattr(socket.socket, 'connect', _CONNECT)
    path = tmp_path / 'society.sock'
    configure_socket('society', str(path))
    with _society_socket(path, LineageReadProcessPool(0)):
        client = SocietyServiceClient(path, timeout=3)
        with pytest.raises(CommittedProjectionError) as remote:
            client.resident.get_resident(rid, 'sample_admin')
        assert remote.value.details['projection_failures'][0]['resident_id'] == rid
        monkeypatch.setattr(resource_client, 'sync_resident_resource_bundles', publish)
        ResidentResourceProjectionWorker(store, resource_client).confirm(rid)
        store.put_resident_record(rid, {**pending, 'registration_state': 'initializing'})
        result = client.resident.get_resident(rid, 'sample_admin')
        assert result['resident_id'] == rid
        assert store.resident_record(rid)['registration_state'] == 'ready'
