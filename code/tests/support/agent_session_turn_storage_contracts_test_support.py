"""Shared test fixtures for wall08 round4 session gaps."""

from __future__ import annotations
from contextlib import contextmanager
import json
import socket
from pathlib import Path
import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch
import pytest
from management_common.local_ipc import local_transport, rendezvous_path
from management_portal.execution.accounts.accounts import ExecutionAccounts
from management_portal.execution import service as service_module
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.execution.contracts import ExecutionRequest, SessionOptions
from management_portal.execution.scheduler.service import Scheduler
from management_portal.execution.service import ExecutionPreparation, ExecutionService, ExecutionServiceServer
from management_portal.execution.session.manager import SessionManager
from management_portal.execution.transport import ExecutionServiceClient


@contextmanager
def status_reader(socket_path, instance):
    from tests.support.isolated_owner_test_support import local_connections_only

    with (
        local_connections_only(unix_paths=[socket_path]),
        patch.object(service_module, "get_notification_publisher", return_value=Mock()),
        ExecutionServiceServer(socket_path, Scheduler(accounts=ExecutionAccounts(())), instance=instance) as server,
    ):
        yield server


def _turn_store(tmp_path, monkeypatch):
    original_connect = socket.socket.connect

    endpoints = (tmp_path / 'primary.sock', *(tmp_path / reader / 'execution-service.sock'
                                             for reader in ('first', 'second')))

    def connect_local(connection, address):
        if connection.family == socket.AF_UNIX:
            assert Path(address) in endpoints
        else:
            assert connection.family == socket.AF_INET and address[0] == '127.0.0.1'
            # Long socket paths use an authenticated loopback listener for this endpoint.
            ports = {json.loads(record.read_bytes())['port']
                     for endpoint in endpoints if local_transport(endpoint) == 'tcp'
                     for record in [rendezvous_path(endpoint)] if record.is_file()}
            assert address[1] in ports
        return original_connect(connection, address)

    monkeypatch.setattr(socket.socket, 'connect', connect_local)
    monkeypatch.setattr(service_module, 'get_notification_publisher', lambda: Mock())
    store = AgentDataStore()
    scheduler = Scheduler(accounts=ExecutionAccounts(()), capacity_limits={'codex:round4-fixture': 2},
                          dispatch_interval_min_seconds=0, dispatch_interval_max_seconds=0)
    manager = SessionManager(agent_data=store)
    return SimpleNamespace(store=store, scheduler=scheduler, manager=manager, tmp_path=tmp_path)


@pytest.fixture
def isolated_turn_store(tmp_path, monkeypatch):
    return _turn_store(tmp_path, monkeypatch)


@pytest.fixture
def isolated_rpc(tmp_path, monkeypatch):
    case = _turn_store(tmp_path, monkeypatch)
    preparation = ExecutionPreparation(session_manager=case.manager, accounts=case.scheduler.accounts)
    path = case.tmp_path / 'primary.sock'
    with ExecutionServiceServer(path, case.scheduler, agent_data=case.store, preparation=preparation) as server:
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
        thread.start()
        try:
            assert server.started.wait(2)
            service = ExecutionService(client=ExecutionServiceClient(path, timeout=2))
            case.service = service
            yield case
        finally:
            if server.started.is_set():
                server.shutdown()
            thread.join(2)
            assert not thread.is_alive()


def active_request(fixture):
    worker_id = 'round4-synthetic-worker'
    scheduler = fixture.scheduler
    scheduler.register_worker(worker_id=worker_id, build_id='round4-test', capabilities=['agent_session:codex'])
    request = ExecutionRequest.new(actor='round4-test', prompt='synthetic, never dispatched',
                                   service_type='agent_session', provider='codex', operation='turn',
                                   session=SessionOptions(backend_route_id='round4-fixture'))
    scheduler.submit(request)
    claim = scheduler.claim(worker_id=worker_id, capabilities=['agent_session:codex'])
    assert claim['claimed'] is True
    owner = {'worker_id': worker_id, 'claim_token': claim['claim_token']}
    scheduler.start(request.execution_id, **owner)
    scheduler.checkpoint(request.execution_id, **owner,
                         checkpoint={'turn_id': 'synthetic-turn', 'resumable': True})
    return request, owner
