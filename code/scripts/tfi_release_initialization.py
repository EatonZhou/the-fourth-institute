"""Installer-owned boundary for the exporter-owned feature defaults helper.

The installer runs these steps in a child process with the new instance's code
environment, after its database is imported and before any application service
starts. They read the instance from PORTAL_INSTANCE_ROOT.
"""
from pathlib import Path
import json
import os
import sys


def verify_frozen():
    """Read-only proof that imported tasks, event sources and sessions are frozen."""
    from management_common.postgres.database import pooled_connection
    from management_portal.distribution.history import verify_frozen as verify
    with pooled_connection(os.environ['PORTAL_DATABASE_URL']) as connection:
        connection.execute('SET TRANSACTION READ ONLY')
        return {**verify(connection), 'verification': 'target-database-read-only'}


def initialize(engineering):
    from management_common.postgres.database import pooled_connection
    from management_common.instance.manifest import load
    from management_common.portal.release_events import install as install_publication_storage
    from management_portal.distribution.initialization import initialize as apply_defaults
    from scripts.portal_content_install import install_engineering_content

    instance = load()
    with pooled_connection(os.environ['PORTAL_DATABASE_URL'], autocommit=True) as connection:
        refresh_imported_chat(connection)

        def prepare_target(verified_manifest):
            nonlocal manifest, directory_dependencies
            manifest = verified_manifest
            # Published-content owners run in separate interpreters. Their
            # Registry reads must see the committed Resource dependencies.
            with connection.transaction():
                directory_dependencies = initialize_directory_dependencies(connection)
            # Society can start before the instance's first local publication.
            install_publication_storage()

        manifest = directory_dependencies = None
        content = install_engineering_content(engineering, instance.root, prepare_target=prepare_target)
        with connection.transaction():
            result = apply_defaults(manifest, connection, instance, site_config_path=instance.root / 'site.json')
        result['directory_dependencies'] = directory_dependencies
    # After the installer transaction commits, reconcile code-owned identities
    # even for an installation that deliberately leaves its services stopped.
    result['lineage_folders'] = initialize_imported_lineages()
    result["published_content"] = content
    result["portal_tools"] = content["owners"]["tools"]["tools"]
    return result


def refresh_imported_chat(connection):
    """Bring restored traces up to date before the first service can read them."""
    from management_portal.execution.agent_data.data_store import AgentDataStore

    store = AgentDataStore()
    table = f'"{store.database.schema}".chat_message_positions'
    if connection.execute('SELECT to_regclass(%s)', (table,)).fetchone()[0]:
        store.bring_chat_current()


def initialize_imported_lineages():
    """Complete imported definitions in the new, offline installation."""
    from management_common.instance.locations import stored_location
    from management_common.portal.database import portal_database
    from management_portal.resources.workspace.store import get_workspace_store
    from management_portal.identity.resource_ids import creation_candidate_id
    from management_portal.society_service.lineage.state import initialize_lineage_folder
    from management_portal.society_service.lineage.storage import lineage_folder_for_project

    database = portal_database(schema='society')
    with database.readonly_snapshot() as connection:
        if not connection.execute("SELECT to_regclass('lineages')").fetchone()[0]:
            return 0
        lineages = connection.execute(
            'SELECT lineage_id,project_id,title FROM lineages'
        ).fetchall()
    store = get_workspace_store()
    with database.transaction() as connection:
        for lineage in lineages:
            lid = lineage['lineage_id']
            folder = lineage_folder_for_project(lid, lineage['project_id'])
            workspace = folder / 'workspace'
            row = connection.execute(
                f'SELECT owner_id FROM {store.table} WHERE path=%s',
                (stored_location(workspace),),
            ).fetchone()
            if row and row['owner_id'] != lid:
                raise ValueError(f'Imported Lineage Workspace has another owner: {lid}')
            initialize_lineage_folder(folder, dict(lineage))
            if not row:
                store.ensure(creation_candidate_id('workspace'), str(workspace),
                             owner_id=lid, connection=connection)
    return len(lineages)


def initialize_directory_dependencies(connection):
    """Installer's imported or empty database, before application services start."""
    from management_common.postgres.database import PostgresConnection, _portal_row_factory
    from management_portal.resource_composition import initialize_installed_dependencies
    connection.row_factory = _portal_row_factory
    from management_portal.resources.registry_store import initialize_directory_owner
    from management_portal.resources.content_directories import import_restored
    from management_common.portal.database import portal_database
    from management_common.tasks.schema import install_schema as install_task_schema, schema as task_schema
    wrapped = PostgresConnection(connection)
    wrapped.execute(f"CREATE SCHEMA IF NOT EXISTS {task_schema()}")
    install_task_schema(wrapped)
    initialize_directory_owner(wrapped)
    # An archive can include the registry view while omitting source deletion records.
    # Workspace guards need the target registry before the dependency backfill.
    from management_common.state import deletions
    deletions.initialize(wrapped)
    from management_portal.resources.registry_store import initialize_current_owner_tables
    from management_portal.resources.repo_store import import_restored as import_repos
    schema=portal_database(schema='resource_registry').schema
    initialize_current_owner_tables(wrapped,schema)
    import_restored(wrapped,schema)
    import_repos(wrapped,schema)
    from management_portal.resources.discovery_store import import_restored as import_discovery
    import_discovery(wrapped,schema)
    from management_portal.resources.live_source_store import import_restored as import_live
    from management_portal.resources.projection_release_store import import_restored as import_projection_releases
    import_live(wrapped,schema)
    import_projection_releases(wrapped,schema)
    from management_portal.resources.registration_control_store import import_restored as import_controls
    import_controls(wrapped,schema)
    from management_portal.resources.lifecycle_record_store import import_restored as import_lifecycle
    import_lifecycle(wrapped,schema)
    from management_common.feature_contributions import contributions
    for _feature, restore in contributions('distribution.restore_resources'):
        restore(wrapped, schema)
    # Distribution redacts directory_json. Each restored identity owns its
    # directory on this instance; the dependency backfill validates that owner.
    society = portal_database(schema='society').schema
    from psycopg import sql
    for name, key in (('lineages', 'lineage_id'), ('residents', 'resident_id')):
        table = sql.Identifier(society, name)
        if wrapped.execute('SELECT to_regclass(%s)', (table.as_string(),)).fetchone()[0]:
            wrapped.execute(sql.SQL("UPDATE {} SET directory_json=jsonb_build_object('owner_id', {}) "
                                    "WHERE directory_json IS NULL").format(table, sql.Identifier(key)))
    return initialize_installed_dependencies(wrapped)


def restore_lineage_events(engineering):
    """Explicit offline repair, bound to this installation's original seed."""
    from management_common.postgres.database import pooled_connection
    from management_common.instance.manifest import load
    from management_portal.distribution.initialization import restore_lineage_events as restore
    instance = load()
    document = json.loads(Path(engineering).read_text(encoding='utf-8'))
    manifest = document.get('engineering', document)
    seed_version = instance.document.get('seed_version')
    if not isinstance(seed_version, str) or not seed_version.strip() or manifest.get('run_id') != seed_version:
        raise ValueError('Repair manifest must match the installed seed_version')
    if manifest.get('history_freeze', {}).get('event_sources_paused') is not True:
        raise ValueError('Repair requires an explicitly frozen release seed')
    with pooled_connection(os.environ['PORTAL_DATABASE_URL'], autocommit=True) as connection:
        return restore(manifest, connection)


if __name__ == '__main__':
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    command = sys.argv[1:2]
    if command == ['verify-frozen'] and len(sys.argv) == 2:
        result = verify_frozen()
    elif command == ['initialize-seed'] and len(sys.argv) == 3:
        from management_common.instance.manifest import load
        from management_portal.distribution.seed_initialization import initialize as initialize_seed
        result = initialize_seed(json.loads(Path(sys.argv[2]).read_text(encoding='utf-8')), load())
    elif command == ['initialize'] and len(sys.argv) == 3:
        result = initialize(sys.argv[2])
    elif command == ['restore-lineage-events'] and len(sys.argv) == 3:
        result = restore_lineage_events(sys.argv[2])
    else:
        raise SystemExit('Usage: tfi_release_initialization.py verify-frozen | initialize <engineering manifest> | restore-lineage-events <original seed manifest>')
    print(json.dumps(result, ensure_ascii=False))
