"""Explicit authentication setup for cases that own synthetic Portal sockets."""
from tests.support.runtime_configuration_support import configure_runtime, configure_service_mode, configure_socket, configure_option
from management_common.runtime_configuration import configuration
from pathlib import Path

import pytest

from management_common.rpc_auth import RpcAuthenticator


@pytest.fixture
def socket_rpc_authenticator(monkeypatch):
    # A test socket owns its key beside the socket, never in a deployed instance.
    configure_runtime(signing_key_path=None)

    def create(socket_path):
        return RpcAuthenticator(Path(socket_path))

    return create
