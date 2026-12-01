"""Cross-instance cache isolation with real databases and identical schema names.

:module: platform.data
"""
from dataclasses import replace
import importlib
from pathlib import Path
import shlex
from unittest.mock import patch
import pytest
import psycopg
from psycopg.conninfo import make_conninfo
from management_common.instance.manifest import load
from management_common.runtime_configuration import RuntimeConfiguration, using_configuration
from management_common.postgres.database import close_all_database_pools
from tests.support.instance_test_support import write_instance
from tests.core.management_common.postgres_test_database import start_disposable_cluster

CASES = [['management_common.portal.release_events', 'domain'], ['management_common.provider.validation_timeouts', 'domain'], ['management_portal.permission_system.access.access_audit_store', 'database'], ['management_portal.features.article.build_store', 'database'], ['management_portal.features.article.comments', 'database'], ['management_portal.identity.avatar_database', 'database'], ['management_portal.features.chatroom.store', 'database'], ['management_portal.society_service.conversation.receipt_store', 'database'], ['management_portal.distribution.store', 'database'], ['management_portal.execution.accounts.login', 'login_store'], ['management_portal.execution.accounts.registrations', 'database'], ['management_portal.permission_system.access.identity_store', 'database'], ['management_portal.resources.mailbox_todos', 'database'], ['management_portal.execution.providers.model_api_store', 'database'], ['management_portal.features.notice_board.store', 'database'], ['management_portal.features.paper.state_store', 'database'], ['management_portal.identity.presentation_store', 'database'], ['management_portal.features.pulse.publication_store', 'database'], ['management_portal.features.projects.map_store', 'database'], ['management_portal.resources.semantic_search_store', 'database'], ['management_portal.society_service.script_runs.store', 'domain'], ['management_portal.society_service.templates.persistence', 'database'], ['management_portal.features.telepus.contacts_store', 'database'], ['management_portal.features.wall.store', 'database']]

@pytest.fixture(scope='module')
def instances(tmp_path_factory):
    root = tmp_path_factory.mktemp('instance-cache')
    endpoint = start_disposable_cluster()
    configs = []
    with psycopg.connect(endpoint, autocommit=True) as conn:
        for name in ('cache_instance_a', 'cache_instance_b'):
            conn.execute('CREATE DATABASE ' + name)
            instance_root = write_instance(root / name)
            secrets = instance_root / 'secrets'
            secrets.mkdir()
            secret = secrets / 'postgres.env'
            secret.write_text('PORTAL_DATABASE_URL=' + shlex.quote(make_conninfo(endpoint, dbname=name)) + '\n')
            secret.chmod(0o600)
            configs.append(RuntimeConfiguration(instance=load(instance_root)))
    with patch.dict('os.environ', {'PORTAL_INSTANCE_ROOT': str(configs[0].manifest.root)}), using_configuration(configs[0]):
        yield configs
    close_all_database_pools()

@pytest.mark.parametrize('module_name,factory_name', CASES)
def test_same_schema_never_reads_other_instance(instances, module_name, factory_name):
    a, b = instances
    factory = getattr(importlib.import_module(module_name), factory_name)
    with using_configuration(a):
        first = factory()
        with first.database.install_schema() as conn:
            conn.execute('CREATE TABLE IF NOT EXISTS b3_cache_probe (marker TEXT)')
            conn.execute('TRUNCATE b3_cache_probe')
            conn.execute("INSERT INTO b3_cache_probe VALUES ('only-a')")
    with using_configuration(b):
        second = factory()
        with second.database.install_schema() as conn:
            conn.execute('CREATE TABLE IF NOT EXISTS b3_cache_probe (marker TEXT)')
            rows = conn.execute('SELECT marker FROM b3_cache_probe').fetchall()
            assert not rows, 'instance B read the probe written only to instance A'
            conn.execute("INSERT INTO b3_cache_probe VALUES ('only-b')")
        assert first is not second
        assert first.database.schema == second.database.schema
    with using_configuration(a):
        assert factory() is first
        with factory().database.read() as conn:
            assert [row[0] for row in conn.execute('SELECT marker FROM b3_cache_probe')] == ['only-a']
    with using_configuration(b):
        with second.database.transaction() as conn:
            conn.execute('TRUNCATE b3_cache_probe')


def test_secret_route_change_invalidates_cached_domain(instances):
    from management_common.provider.validation_timeouts import domain
    a, b = instances
    secret = a.manifest.directory('secrets') / 'postgres.env'
    original = secret.read_bytes()
    try:
        with using_configuration(a):
            first = domain()
            secret.write_bytes((b.manifest.directory('secrets') / 'postgres.env').read_bytes())
            second = domain()
            assert second is not first
            with second.database.read() as conn:
                assert conn.execute('SELECT current_database()').fetchone()[0] == 'cache_instance_b'
            secret.unlink()
            with pytest.raises(RuntimeError, match='requires its database endpoint'):
                domain()
    finally:
        secret.write_bytes(original)
        secret.chmod(0o600)
