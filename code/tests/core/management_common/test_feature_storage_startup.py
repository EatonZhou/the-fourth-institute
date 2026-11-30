"""Resource startup owns feature installation; Web never installs.

:module: resource.service
"""
from dataclasses import replace
from pathlib import Path
import re
import socket
import sys

import psycopg
import pytest

from management_common.runtime_configuration import using_configuration, configure_process
from tests.support.feature_storage_installation_support import configured, runtime  # noqa: F401 - fixtures


def test_resource_main_installs_before_real_socket_bind(configured, tmp_path, monkeypatch):
    from management_portal import feature_storage; from management_portal.permission_system.access import identity_store
    from management_portal.resources import server
    from management_common import loaded_modules
    order = []
    install = feature_storage.install_feature_storage
    def observed_install():
        order.append('feature-install')
        install()
    monkeypatch.setattr(feature_storage, 'install_feature_storage', observed_install)
    monkeypatch.setattr(loaded_modules, 'track', lambda: None)
    path = tmp_path / 'resource.sock'
    monkeypatch.setattr(sys, 'argv', ['resource', '--socket', str(path)])
    constructor = server.ResourceServiceServer
    def construct(*args, **kwargs):
        assert identity_store.user_status('missing') is None
        assert order == ['feature-install']
        order.append('bind')
        return constructor(*args, **kwargs)
    monkeypatch.setattr(server, 'ResourceServiceServer', construct)
    def observe_listener(instance):
        try:
            assert order == ['feature-install', 'bind']
            assert instance.socket.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN) == 1
            assert path.exists()
            order.append('listening')
        finally:
            instance.server_close()
    monkeypatch.setattr(server, 'serve_until_stopped', observe_listener)
    with using_configuration(replace(configured, notifications_enabled=False, watch_filesystem=False)):
        assert server.main() == 0
    assert order == ['feature-install', 'bind', 'listening']


def test_resource_install_failure_never_constructs_listener(configured, tmp_path, monkeypatch):
    from management_portal import feature_storage; from management_portal.permission_system.access import identity_store
    from management_portal.resources import server
    from management_common import loaded_modules
    path = tmp_path / 'failed.sock'
    monkeypatch.setattr(sys, 'argv', ['resource', '--socket', str(path)])
    monkeypatch.setattr(loaded_modules, 'track', lambda: None)
    # Execute the real aggregate and first owner's real transaction, failing SQL.
    owner = identity_store.database()
    monkeypatch.setattr(owner, 'ddl', owner.ddl + '\nSELECT 1/0;')
    def forbidden(*args, **kwargs):
        pytest.fail('server constructed before successful storage installation')
    monkeypatch.setattr(server, 'ResourceServiceServer', forbidden)
    with pytest.raises(psycopg.errors.DivisionByZero):
        server.main()
    assert not path.exists()
    with psycopg.connect(configured.database_url) as conn:
        assert not conn.execute('SELECT 1 FROM pg_namespace WHERE nspname=%s', (owner.database.schema,)).fetchone()


def test_web_main_never_installs_or_sends_ddl(configured, monkeypatch):
    from management_portal import feature_storage; from management_portal.web import web_server; from management_portal.permission_system.access import identity_store
    from management_portal.society_service import memory_profile
    # Storage provisioned by the Resource aggregate before switching process role.
    feature_storage.install_feature_storage()
    execute = psycopg.Connection.execute
    statements = []
    def no_ddl(connection, query, *args, **kwargs):
        statements.append(str(query))
        assert not re.search(r'\b(CREATE|ALTER|DROP)\b', str(query), re.I)
        return execute(connection, query, *args, **kwargs)
    def forbidden(): pytest.fail('Web invoked the feature schema installer')
    monkeypatch.setattr(feature_storage, 'install_feature_storage', forbidden)
    monkeypatch.setattr(psycopg.Connection, 'execute', no_ddl)
    monkeypatch.setattr(web_server, 'prepare', lambda *_: None)
    monkeypatch.setattr(memory_profile, 'install', lambda **_: None)
    class Server:
        def __init__(self, config):
            self.config = config
        def run(self):
            # Real ASGI import through uvicorn, not a dummy app.
            self.config.load()
            assert identity_store.user_status('missing') is None
    monkeypatch.setattr(web_server, 'PortalWebServer', Server)
    configure_process(component='web')
    web_server.main(['--host','127.0.0.1','--port','8777'])
    assert any('user_accounts' in q for q in statements)
    assert 'install_feature_storage' not in Path(web_server.__file__).read_text()
