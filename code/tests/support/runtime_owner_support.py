"""Test database lifetime and ordered shutdown of the in-process owners."""

import time

from management_common.postgres.database import close_all_database_pools
from management_portal.execution.accounts import accounts, registration_store
from management_portal.execution.agent_data import data_store as agent_data_store
from management_portal.identity import agent_token_auth
from management_portal.notifications import close_notifications
from management_portal.permission_system import forget_implementation
from management_portal.workbench.integration import resource_index_backend
from management_portal.resources import registry_store
from management_portal.society_service import state_store as lineage_data_store
from management_portal.society_service.resident import conversation_stream


def reset_agent_data_store() -> None:
    """Forget the process AgentData store; the next read builds one for the current database."""
    with agent_data_store._STORE_LOCK:
        agent_data_store._STORE = None


def reset_registry_store() -> None:
    """Forget the process registry store; the next read builds and installs a fresh one."""
    with registry_store._STORE_LOCK:
        registry_store._STORE = None


def reset_lineage_data_store() -> None:
    """Forget the process Lineage data store."""
    with lineage_data_store._STORE_LOCK:
        lineage_data_store._STORE = None


def reset_conversation_repositories() -> None:
    """Forget the per-database Resident conversation repositories."""
    with conversation_stream._REPOSITORIES_LOCK:
        conversation_stream._REPOSITORIES.clear()


def reset_process_owners() -> None:
    """Stop producers and discard their process stores before closing database pools."""

    close_notifications()
    with resource_index_backend._SERVICE_LOCK:
        index_service = resource_index_backend._SERVICE
        resource_index_backend._SERVICE = None
    if index_service is not None:
        index_service.adapter_layer.stop()
    with agent_token_auth._STORES_LOCK:
        agent_token_auth._STORE = None
    # Fixture TRUNCATE skips the row notifications used by catalog readers.
    registration_store._registrations_cache.clear()
    accounts._DEFAULT_CATALOGS.clear()
    reset_agent_data_store()
    reset_lineage_data_store()
    reset_registry_store()
    reset_conversation_repositories()
    forget_implementation()
    close_all_database_pools()


def reset_test_database(database_url: str, namespace: str) -> None:
    """Reset test data without changing the production database route."""

    reset_process_owners()
    import psycopg
    from psycopg import sql

    prefix = f"{namespace}_"
    contract_tables = {
        "directory_dependency_state",
        "projection_meta",
        "state_schema",
    }
    for attempt in range(5):
        try:
            # A case may remove/change the route while checking configuration.
            # Cleanup always targets the isolated server selected at startup.
            with psycopg.connect(database_url, autocommit=True) as connection:
                all_tables = list(connection.execute(
                    "SELECT schemaname, tablename FROM pg_tables "
                    "WHERE schemaname LIKE %s ORDER BY schemaname, tablename",
                    (f"{prefix}%",),
                ))
                tables = [row for row in all_tables if str(row[1]) not in contract_tables]
                if tables:
                    relation_list = sql.SQL(", ").join(
                        sql.Identifier(str(schema), str(table))
                        for schema, table in tables
                    )
                    with connection.transaction():
                        connection.execute(
                            sql.SQL("TRUNCATE {} RESTART IDENTITY CASCADE").format(relation_list)
                        )
                        settings_schema = f"{namespace}_execution_runtime"
                        if (settings_schema, "service_settings") in tables:
                            # A fresh Execution installation has one required row.
                            # Restore its defaults without running DDL or retaining case settings.
                            connection.execute(
                                sql.SQL("INSERT INTO {} (singleton, provider_timing_proxy_enabled) VALUES (1, TRUE)")
                                .format(sql.Identifier(settings_schema, "service_settings"))
                            )
            break
        except psycopg.errors.DeadlockDetected:
            if attempt == 4:
                raise
            time.sleep(0.05 * (attempt + 1))
    reset_process_owners()


def drop_test_database_schemas(database_url: str, namespace: str) -> None:
    """Drop the test session schemas from its isolated database."""

    reset_process_owners()
    import psycopg
    from psycopg import sql

    with psycopg.connect(database_url, autocommit=True) as connection:
        schemas = [
            str(row[0])
            for row in connection.execute(
                "SELECT nspname FROM pg_namespace WHERE nspname LIKE %s",
                (f"{namespace}_%",),
            )
            if str(row[0]).startswith(f"{namespace}_")
        ]
        for schema in schemas:
            connection.execute(
                sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema))
            )


def install_test_owner_storage() -> None:
    """Install the isolated namespace through the service owners' public entrypoints."""
    from management_common.portal.database import portal_database
    from management_portal.execution.schema import install_execution_schema
    from management_portal.resources.storage import install_resource_storage
    from management_portal.society_service.startup import install as install_society_storage
    from management_portal.resource_composition import initialize_installed_dependencies

    install_resource_storage()
    install_society_storage()
    install_execution_schema()
    portal_database(schema="directory_lifecycle").write(initialize_installed_dependencies)


def reset_port_overrides_for_tests() -> None:
    """Remove test overrides after MonkeyPatch restores forwarding ports."""
    from management_portal.society_service import domain_ports

    fields = {"_name", "_implementation", "_lock", "_bound", "_handler"}
    for port in tuple(vars(domain_ports).values()):
        if isinstance(port, type) or type(port).__module__ != domain_ports.__name__:
            continue
        for target in (port, vars(port).get("_bound")):
            if target is not None:
                for name in vars(target).keys() - fields:
                    delattr(target, name)
