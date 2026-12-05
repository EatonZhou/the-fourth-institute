"""ResourceService-owned schema installation, invoked before serving requests.

Ordinary stores use installed tables. This entrypoint installs the current
shape; historical data conversion belongs to explicit offline maintenance.
"""


def install_resource_storage(*, install_permissions=True):
    from .service_ports import service_ports
    from management_common.directory.cleanup_store import install_directory_storage
    from .registry_store import get_registry_store
    from .workspace.store import get_workspace_store
    from .registration import ResourceRegistrationStore
    from .resource_types import ResourceTypeStateStore
    from .content_changes import ContentChangeStore
    from management_common.tasks.store import install as install_business_tasks
    from .creation import initialize_creation_schema
    from management_common.portal.database import portal_database
    from management_portal.hatg.store import create_schema as install_instruction_tables

    startup = service_ports()
    install_business_tasks()
    startup.install_feature_storage()
    install_directory_storage()
    get_registry_store().install()
    from .tool_storage import install_tool_storage
    install_tool_storage()
    from .device_store import install as install_device_storage
    install_device_storage()
    get_workspace_store().install()
    ResourceRegistrationStore().install()
    ResourceTypeStateStore().install()
    ContentChangeStore().install()
    directory = portal_database(schema="directory_lifecycle")
    with directory.install_schema() as connection:
        initialize_creation_schema(connection, directory.schema)
        from management_common.state.registry import install_notifications
        from .state_declaration import STATE
        install_notifications(connection, (STATE,))
    startup.install_index_storage()
    # Web is a dependent client and never installs tables itself.
    for schema in ("resource_instructions", "web_instructions"):
        instructions = portal_database(schema=schema)
        with instructions.install_schema() as connection:
            install_instruction_tables(connection)
    startup.install_workbench_storage()
    if install_permissions:
        from management_portal.permission_system import install_storage
        install_storage()
