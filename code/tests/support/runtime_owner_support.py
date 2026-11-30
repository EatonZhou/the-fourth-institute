"""Test database lifetime and ordered shutdown of the in-process owners."""

import time

from management_common.postgres.database import close_all_database_pools
from management_portal.execution.agent_data.data_store import reset_agent_data_store_for_tests
from management_portal.execution.harness.evolution import PolicyCellCache
from management_portal.identity import agent_token_auth
from management_portal.notifications import close_notifications
from management_portal.permission_system import forget_implementation, forget_mode
from management_portal.workbench.integration import resource_index_backend
from management_portal.resources.registry_store import reset_registry_store_for_tests
from management_portal.society_service.resident.conversation_stream import reset_repositories_for_tests
from management_portal.society_service.state_store import reset_lineage_data_store_for_tests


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
    reset_agent_data_store_for_tests()
    reset_lineage_data_store_for_tests()
    reset_registry_store_for_tests()
    reset_repositories_for_tests()
    PolicyCellCache.reset_for_tests()
    forget_implementation()
    forget_mode()
    close_all_database_pools()


def reset_test_database(database_url: str, namespace: str) -> None:
    """Reset test data without changing the production database route."""

    reset_process_owners()
    import psycopg
    from psycopg import sql
    from management_portal.society_service.workspace_dependencies import _MOVE_EPOCH

    prefix = f"{namespace}_"
    contract_tables = {
        "agent_store_meta",
        "directory_dependency_state",
        "execution_store_meta",
        "lineage_meta",
        "projection_meta",
        "resource_index_meta",
        "registry_meta",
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
                # Keep installation metadata, including the Workspace move
                # fence epoch. A Lineage timer lease belongs to just one case.
                for schema, table in all_tables:
                    if str(table) == "lineage_meta":
                        connection.execute(
                            sql.SQL("DELETE FROM {} WHERE NOT (key = ANY(%s))").format(
                                sql.Identifier(str(schema), str(table))
                            ),
                            (["schema", "user_pending_requests", _MOVE_EPOCH],),
                        )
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
