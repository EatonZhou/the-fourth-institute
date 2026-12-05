"""Real empty database exercise for minimal-seed delivery; no service manager."""
from pathlib import Path
import json
import os
import subprocess
import sys


def bind_local_owners():
    from management_common.runtime_configuration import RuntimeConfiguration, bind_configuration
    bind_configuration(RuntimeConfiguration(database_url=os.environ['PORTAL_DATABASE_URL'], database_namespace='',
        local_services=frozenset({'society', 'resource'}), isa_routing='local',
        notifications_enabled=False, watch_filesystem=False))


def run_seed():
    """Run the seed owner in its own interpreter with this fixture's local services."""
    import runpy
    from management_portal.resources import get_resource_service
    from management_common.postgres.database import close_all_database_pools

    bind_local_owners()
    sys.argv[1] = 'initialize-seed'
    runpy.run_module('scripts.tfi_release_initialization', run_name='__main__')
    index = get_resource_service()._index()
    try:
        assert index.wait_for_refresh(), 'seed indexing failed or timed out'
    finally:
        index.adapter_layer.stop(timeout=30)
        close_all_database_pools()


def main():
    root, engineering = map(Path, sys.argv[1:])
    from tests.core.management_common.postgres_test_database import start_disposable_cluster
    dsn = start_disposable_cluster()
    from tests.support.instance_test_support import write_instance
    from management_common import host_instances
    host_instances.user_home = lambda: root / 'isolated-host-home'
    write_instance(root)
    instance_document = json.loads((root / 'instance.json').read_text())
    instance_document['seed_version'] = json.loads(engineering.read_text())['run_id']
    (root / 'instance.json').write_text(json.dumps(instance_document))
    os.environ['PORTAL_INSTANCE_ROOT'] = str(root)
    os.environ['PORTAL_DATABASE_URL'] = dsn
    bind_local_owners()
    from management_common.instance.manifest import load
    from scripts.tfi_release_install import copy_area_content, directory_replacements
    instance = load()
    from management_common.file.permissions import atomic_write_private_bytes, ensure_private_directory
    import shlex

    secrets = instance.directory('secrets')
    ensure_private_directory(secrets)
    atomic_write_private_bytes(secrets / 'postgres.env',
                               ('PORTAL_DATABASE_URL=' + shlex.quote(dsn) + '\n').encode())
    manifest = json.loads(engineering.read_text())
    copy_area_content(manifest, engineering.parent, instance, directory_replacements(manifest, instance.code_root()))
    import psycopg
    with psycopg.connect(dsn) as connection:
        connection.execute((engineering.parent / manifest['database']['path']).read_text())
    # Match initialize_features(): each offline entry point exits before the next.
    # Inherit stderr so the outer Case observes index and installer diagnostics.
    def install_step(command, *args):
        code = engineering.parent / 'code'
        if command == 'initialize-seed':
            # A local Resource owner delivers the real change without a running socket service.
            arguments = ['-m', 'tests.fixtures.minimal_seed_install', '--seed', *args]
        else:
            arguments = [str(code / 'scripts/tfi_release_initialization.py'), command, *args]
        result = subprocess.run(
            [sys.executable, *arguments],
            cwd=code, stdout=subprocess.PIPE, text=True, check=True,
        )
        return json.loads(result.stdout)

    result = install_step('initialize-seed', engineering)
    assert install_step('verify-frozen')['passed'] is True
    features = install_step('initialize', engineering)
    assert features['work_dispatched'] is False

    # Local activity between installations must finish before offline DDL starts.
    from management_portal.resources import get_resource_service, project_registry
    from management_common.postgres.database import close_all_database_pools
    index = get_resource_service()._index()
    try:
        check_installed(instance, manifest, dsn)
        with project_registry.mutate() as document:
            document['projects'][0]['description'] = 'local edit'
        refreshed = index.refresh(adapters=['project_knowledge'], wait=True)
        assert refreshed['finished'] and not refreshed['status']['adapters']['project_knowledge'].get('last_error')
        assert index.wait_for_refresh()
    finally:
        index.adapter_layer.stop(timeout=30)
        close_all_database_pools()

    attachment = instance.area('uploads') / 'local-user-file.txt'
    attachment.parent.mkdir(parents=True, exist_ok=True)
    attachment.write_text('keep')
    install_step('initialize-seed', engineering)
    assert project_registry.projects_readonly()[0]['description'] == 'local edit'
    assert attachment.read_text() == 'keep'
    print(json.dumps({'seed': result, 'freeze': 'passed', 'current_schema': True,
                      'owner_initialization': features['status'], 'extra_user_data': False,
                      'retry_preserves_local_data': True}, ensure_ascii=False))


def check_installed(instance, manifest, dsn):
    import psycopg
    # Read schemas and real project facts after the installer has run.
    from management_portal.resources import project_registry
    projects = project_registry.projects()
    assert {p['id'] for p in projects} == {p['id'] for p in manifest['minimal_seed']['projects']}
    assert all(p['directory'] == {'owner_id': p['id']} for p in projects)
    from management_common.postgres.database import _portal_row_factory
    with psycopg.connect(dsn, row_factory=_portal_row_factory) as connection:
        connection.execute('SET search_path TO society')
        for table in ['residents','lineages','conversation_events']:
            assert connection.execute('SELECT count(*) FROM ' + table).fetchone()[0] == 0
        assert connection.execute(
            "SELECT count(*) FROM lineage_program_work WHERE collection='event_sources'"
        ).fetchone()[0] == 0
        tables = connection.execute("SELECT table_schema,table_name FROM information_schema.tables WHERE table_schema NOT IN ('pg_catalog','information_schema') AND table_type='BASE TABLE'").fetchall()
        empty = {'users','registrations','login_sessions','api_keys','scheme_entries','temporary_credentials'}
        from psycopg import sql
        for row in tables:
            if row['table_name'] in empty:
                assert connection.execute(sql.SQL('SELECT count(*) FROM {}.{}').format(sql.Identifier(row['table_schema']),sql.Identifier(row['table_name']))).fetchone()[0] == 0
    from management_portal.permission_system.scheme.repository import Schemes
    assert Schemes(None).builtin('default')
    from management_portal.resources.resource_index_knowledge import ProjectKnowledgeAdapter
    records, _ = ProjectKnowledgeAdapter().scan()
    import re
    expected = {re.search(r'^kb_id:\s*(\S+)', p.read_text(), re.M)[1]
                for p in (instance.area('projects') / 'AI员工/knowledge_base/decision').glob('*.md')}
    found = {r['resource_id'] for r in records if r['resource_type'] == 'decision'}
    assert found == expected, {'missing': sorted(expected - found), 'unexpected': sorted(found - expected)}


if __name__ == '__main__':
    if sys.argv[1:2] == ['--seed']:
        run_seed()
    else:
        main()
