"""Shared test fixtures for wall08 round4 session gaps."""

from __future__ import annotations
import socket
import threading
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from management_portal.execution.accounts.accounts import ExecutionAccounts
from management_portal.execution import service as service_module
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.execution.contracts import ExecutionRequest, SessionOptions
from management_portal.execution.scheduler.service import Scheduler
from management_portal.execution.service import ExecutionPreparation, ExecutionService, ExecutionServiceServer
from management_portal.execution.session.manager import SessionManager
from management_portal.execution.transport import ExecutionServiceClient


@pytest.fixture
def isolated_rpc(tmp_path, monkeypatch):
    original_connect = socket.socket.connect

    def connect_local(connection, address):
        assert connection.family == socket.AF_UNIX and str(address).startswith(str(tmp_path))
        return original_connect(connection, address)

    monkeypatch.setattr(socket.socket, 'connect', connect_local)
    monkeypatch.setattr(service_module, 'get_notification_publisher', lambda: Mock())
    store = AgentDataStore()
    scheduler = Scheduler(accounts=ExecutionAccounts(()), capacity_limits={'codex:round4-fixture': 2},
                          dispatch_interval_min_seconds=0, dispatch_interval_max_seconds=0)
    manager = SessionManager(agent_data=store)
    preparation = ExecutionPreparation(session_manager=manager, accounts=ExecutionAccounts(()))
    servers = []

    def start(name):
        server = ExecutionServiceServer(tmp_path / name, scheduler, agent_data=store, preparation=preparation)
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
        thread.start()
        assert server.started.wait(2)
        servers.append((server, thread))
        return ExecutionService(client=ExecutionServiceClient(tmp_path / name, timeout=2))

    service = start('primary.sock')
    try:
        yield SimpleNamespace(store=store, scheduler=scheduler, manager=manager, service=service,
                              tmp_path=tmp_path, start=start)
    finally:
        for server, thread in servers:
            server.shutdown()
            server.server_close()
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
