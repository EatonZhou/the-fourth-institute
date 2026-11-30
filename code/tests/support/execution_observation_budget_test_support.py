"""Shared test fixtures for execution observation budget."""

from __future__ import annotations
import threading
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.execution.accounts.accounts import ExecutionAccounts
from management_portal.execution.scheduler.service import Scheduler
from management_portal.execution.service import ExecutionService, ExecutionServiceServer
from management_portal.execution.transport import ExecutionServiceClient


@pytest.fixture
def control_plane(tmp_path):
    scheduler = Scheduler(dispatch_interval_min_seconds=0,
                          dispatch_interval_max_seconds=0)
    preparation = Mock()
    preparation.prepare.side_effect = lambda request: request
    preparation.accounts = ExecutionAccounts(())  # the server reads the execution accounts from preparation
    server = ExecutionServiceServer(
        tmp_path / "execution.sock", scheduler, instance="test", build_id="test",
        preparation=preparation, agent_data=AgentDataStore(),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    assert server.started.wait(1)
    service = ExecutionService(client=ExecutionServiceClient(tmp_path / "execution.sock"))
    worker = "test:observation"
    scheduler.register_worker(worker_id=worker, build_id="test", capabilities=["chat_completion"])
    try:
        yield SimpleNamespace(scheduler=scheduler, service=service, worker=worker)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
