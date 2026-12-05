"""Process configuration behavior, using disposable manifests and explicit ports.

:module: operations.deployment
"""
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from management_common.instance.manifest import load
from management_common.runtime_configuration import (
    RuntimeConfiguration, bind_configuration, configuration, configure_process,
    launch_environment, using_configuration,
)


class RuntimeConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / 'instance'
        self.root.mkdir()
        code = Path(__file__).resolve().parents[3]
        self.document = {
            'name': 'fixture', 'instance_id': 'fixture', 'created_at': '2026-11-30',
            'deployments': {
                'release': {'kind': 'release', 'code_root': str(code), 'web_port': 28086},
                'dev': {'kind': 'dev', 'code_root': str(code), 'web_port': 28087},
            },
            'network': {'bind': '127.0.0.1', 'entry_port': 28085, 'postgres_port': 25432, 'nats_port': 24222},
            'services': {'prefix': 'tfi-fixture', 'components': ['postgres', 'nats', 'web', 'dev-web', 'gateway', 'society', 'resource', 'execution', 'worker']},
            'dependencies': {'postgres': {'bin': '/fixture/bin', 'lib': '/fixture/lib', 'share': '/fixture/share'}},
        }
        (self.root / 'instance.json').write_text(json.dumps(self.document))
        (self.root / 'site.json').write_text('{}')
        self.instance = load(self.root)
        self.config = RuntimeConfiguration(instance=self.instance)
        self.scope = using_configuration(self.config)
        self.scope.__enter__()
        self.addCleanup(self.scope.__exit__, None, None, None)

    def test_modes_are_owner_specific(self):
        for component in self.document['services']['components']:
            current = replace(self.config, component=component)
            for owner in ('web', 'resource', 'society', 'execution'):
                owns = component == owner or (component == 'dev-web' and owner == 'web')
                self.assertEqual(current.owns_service(owner), owns)
                self.assertEqual(current.service_mode(owner), 'local' if owns else 'client')
            self.assertEqual(current.isa_routing, 'socket')

    def test_local_test_service_does_not_claim_process_authority(self):
        from management_portal.resources.rpc_auth import rpc_auth_required
        with using_configuration(replace(self.config, local_services=frozenset({'resource'}))):
            self.assertEqual(configuration().service_mode('resource'), 'local')
            self.assertFalse(rpc_auth_required())
        with using_configuration(replace(self.config, component='resource')):
            self.assertTrue(rpc_auth_required())

    def test_manifest_owns_paths_and_ports_despite_stale_environment(self):
        from management_portal.resources.config import resource_service_socket
        from management_portal.execution.config import execution_service_socket
        from management_common.society_rpc_client import society_service_socket
        from management_portal.notifications.config import nats_url
        with patch.dict(os.environ, {'PORTAL_RESOURCE_SERVICE_SOCKET': '/foreign/resource', 'PORTAL_EXECUTION_SERVICE_SOCKET': '/foreign/execution', 'PORTAL_SOCIETY_SERVICE_SOCKET': '/foreign/society', 'PORTAL_NATS_URL': 'nats://foreign:1', 'PORTAL_RESOURCE_DATABASE_SCHEMA': 'foreign'}):
            for owner, read in [('resource', resource_service_socket), ('execution', execution_service_socket), ('society', society_service_socket)]:
                self.assertEqual(read(), self.root / 'runtime/s' / f'{owner}-service.sock')
            self.assertEqual(nats_url(), 'nats://127.0.0.1:24222')
            self.assertEqual(configuration().resource_schema, 'resource_release')

    def test_shared_default_and_web_deployment_agree(self):
        from management_portal.web import http_instance
        from management_portal.hatg.socket_rpc import web_service_socket
        self.assertEqual(http_instance.deployment(), 'dev')
        self.assertEqual(web_service_socket(), self.root / 'runtime/deployments/dev/web-service.sock')
        with using_configuration(replace(self.config, web_deployment='release')):
            self.assertEqual(http_instance.deployment(), 'release')
            self.assertEqual(web_service_socket(), self.root / 'runtime/deployments/release/web-service.sock')
        self.document['deployments'].pop('dev')
        standalone = replace(self.config, instance=replace(self.instance, document=self.document))
        self.assertEqual(standalone.deployment, 'release')
        with self.assertRaisesRegex(ValueError, 'not registered'):
            replace(standalone, web_deployment='dev').deployment

    def test_explicit_ports_restore_and_are_visible_to_workers(self):
        results = []
        isolated = replace(self.config, database_url='postgresql://fake@localhost/test', database_namespace='isolated', resource_schema='resources', notifications_enabled=False)
        with using_configuration(isolated):
            thread = threading.Thread(target=lambda: results.append(configuration()))
            thread.start(); thread.join()
            self.assertIs(results[0], isolated)
        self.assertIs(configuration(), self.config)
        self.assertNotIn('postgresql', repr(isolated))

    def test_read_worker_pool_policy_is_explicit(self):
        configure_process(component='society', society_read_worker=True)
        from management_common.postgres.database import PostgresDatabase
        db = PostgresDatabase('postgresql://fake@localhost/test', schema='example', max_size=100)
        self.assertTrue(db._shared_schemas)
        self.assertEqual(db._max_size, 2)
        self.assertEqual(db._max_idle, 30)

    def test_database_secret_owner_and_explicit_test_connection(self):
        from management_common.portal.database import portal_database_url, _database_schema
        (self.root / 'secrets').mkdir()
        (self.root / 'secrets/postgres.env').write_text('PORTAL_DATABASE_URL=postgresql://fixture@localhost/fixture\n')
        # The secret owner uses the selected manifest, never a foreign inherited DSN.
        with patch.dict(os.environ, {'PORTAL_INSTANCE_ROOT': str(self.root), 'PORTAL_DATABASE_URL': 'postgresql://foreign/foreign'}):
            self.assertEqual(portal_database_url(), 'postgresql://fixture@localhost/fixture')
        with using_configuration(replace(self.config, database_url='postgresql://test/test', database_namespace='case_1')):
            self.assertEqual(portal_database_url(), 'postgresql://test/test')
            self.assertEqual(_database_schema('identity'), 'case_1_identity')
        self.assertEqual(_database_schema('identity'), 'identity')

    def test_signing_path_preserves_socket_local_key_owner(self):
        from management_common.rpc_auth import rpc_signing_key_file
        with patch.dict(os.environ, {'PORTAL_RESOURCE_RPC_SIGNING_KEY_FILE': '/foreign/key'}):
            self.assertEqual(rpc_signing_key_file(), self.root / 'runtime/s/resource-rpc-signing.key')
            self.assertEqual(rpc_signing_key_file(socket_path='/fixture/private.sock'), Path('/fixture/resource-rpc-signing.key'))
        with using_configuration(replace(self.config, signing_key_path=Path('/fixture/key'))):
            self.assertEqual(rpc_signing_key_file(), Path('/fixture/key'))

    def test_clean_launch_identity_and_real_secret_loading(self):
        from management_common.service_launch_environment import clean_environment
        from management_common.portal import network as portal_network
        (self.root / 'secrets').mkdir()
        (self.root / 'secrets/postgres.env').write_text('PORTAL_DATABASE_URL=postgresql://fixture@localhost/fixture\n')
        with patch('management_portal.execution.shared.service_runtime.code_environment.native_binary', return_value=Path('/fixture/node')), patch.object(portal_network, 'host_routed_environment', side_effect=lambda env: env), patch.dict(os.environ, {'PORTAL_RESOURCE_SERVICE_MODE': 'local', 'PORTAL_ISA_ROUTING': 'local', 'PORTAL_DATABASE_URL': 'foreign'}):
            env = clean_environment(self.instance, component='web')
        self.assertEqual(env['PORTAL_PROCESS_COMPONENT'], 'web')
        self.assertEqual(env['PORTAL_DEPLOYMENT'], 'release')
        self.assertEqual(env['PORTAL_DATABASE_URL'], 'postgresql://fixture@localhost/fixture')
        self.assertNotIn('PORTAL_RESOURCE_SERVICE_MODE', env)
        self.assertNotIn('PORTAL_ISA_ROUTING', env)

    def test_fresh_process_bootstrap_ignores_old_mode_flags(self):
        env = dict(os.environ)
        env.update(launch_environment(self.instance, 'society'))
        env.update(PORTAL_SOCIETY_SERVICE_MODE='client', PORTAL_LINEAGE_READ_WORKER='1')
        command = "from management_common.runtime_configuration import configuration; c=configuration(); print(c.service_mode('society'), c.service_mode('resource'), c.deployment, c.society_read_worker)"
        result = subprocess.run([sys.executable, '-c', command], cwd=Path(__file__).resolve().parents[3], env=env, capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.strip(), 'local client dev False')


if __name__ == '__main__':
    unittest.main()
