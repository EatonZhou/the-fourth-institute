"""Shared test fixtures for wall08 round4 auxiliary gaps."""

from __future__ import annotations
import ipaddress
import socket
import threading
from contextlib import contextmanager
from types import SimpleNamespace
import pytest
from management_portal.execution.providers import ai_socket_relay as relay


@pytest.fixture
def relay_fixture(monkeypatch):
    original_connect = socket.socket.connect
    allowed_ports = set()

    def connect_local(connection, address):
        assert connection.family == socket.AF_INET and address[0] == '127.0.0.1' and address[1] in allowed_ports
        return original_connect(connection, address)

    monkeypatch.setattr(socket.socket, 'connect', connect_local)
    monkeypatch.setattr(relay, '_resolve_resource', lambda resource: {'provider': 'fixture-api', 'model': 'fixed-model'})
    calls = []

    def forward(provider, payload):
        calls.append((provider, payload))
        return 200, {'choices': [{'message': {'content': payload['messages'][-1]['content']}}], 'usage': {'tokens': 3}, 'extra': {'preserved': True}}, 'application/json'

    monkeypatch.setattr(relay, '_forward_chat_completion', forward)

    @contextmanager
    def start(*, networks=None):
        semaphore = threading.BoundedSemaphore(1)
        server = relay.RelayTCPServer(('127.0.0.1', 0), relay.RelayHandler,
                                     allowed_networks=networks if networks is not None else [ipaddress.ip_network('127.0.0.0/8')],
                                     max_bytes=2048, semaphore=semaphore)
        allowed_ports.add(server.server_address[1])
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
        thread.start()
        try:
            yield server, semaphore
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)

    return SimpleNamespace(start=start, calls=calls)


def frame(number=1, **changes):
    return {'version': 1, 'request_id': f'synthetic-{number}', 'resource': 'fixture-resource',
            'payload': {'messages': [{'role': 'user', 'content': f'input-{number}'}]}, **changes}
