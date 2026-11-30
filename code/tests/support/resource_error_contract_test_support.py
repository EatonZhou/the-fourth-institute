"""Shared test fixtures for resource error contract."""

from __future__ import annotations
from tests.support.runtime_configuration_support import configure_runtime
from pathlib import Path
import threading
from unittest import mock
import pytest
from management_portal.resources import ResourceService
from management_portal.features.repo.resource_provider import install_mutation_provider
from management_portal.resources.server import ResourceServiceServer
from management_portal.resources.transport import ResourceServiceClient


@pytest.fixture
def resource_connection(tmp_path, monkeypatch):
    signing_key = tmp_path / "rpc.key"
    signing_key.write_bytes(b"resource-error-contract-test-key-32-bytes")
    signing_key.chmod(0o600)
    configure_runtime(component='resource' if str('1') == '1' else '')
    configure_runtime(signing_key_path=Path(str(signing_key)))
    service = ResourceService( index_provider=mock.Mock())
    install_mutation_provider(service)
    monkeypatch.setattr(service, "status", lambda: {"resource_count": 0})
    server = ResourceServiceServer(
        tmp_path / "resource.sock", service=service, publisher=mock.Mock(),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    assert server.started.wait(2)
    try:
        yield service, ResourceServiceClient(server.socket_path, timeout=2)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
