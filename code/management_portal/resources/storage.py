"""ResourceService-owned schema installation, invoked before serving requests.

Ordinary stores use installed tables. This entrypoint installs the current
shape; historical data conversion belongs to explicit offline maintenance.
"""


def install_resource_storage(*, install_permissions=True):
    from management_portal.feature_storage import install_feature_storage
    install_feature_storage()
    from management_common.directory_cleanup_store import install_directory_storage
    from .registry_store import get_registry_store
    from .workspace_store import get_workspace_store
    from .registration import ResourceRegistrationStore
    from .resource_types import ResourceTypeStateStore
    from .content_changes import ContentChangeStore
    from .creation import initialize_creation_schema
    from management_portal.resource_index_store import install_index_schema
    from management_common.portal_database import portal_database
    from management_portal.hatg.store import create_schema as install_instruction_tables

    install_directory_storage()
    get_registry_store().install()
    get_workspace_store().install()
    ResourceRegistrationStore().install()
    ResourceTypeStateStore().install()
    ContentChangeStore().install()
    directory = portal_database(schema="directory_lifecycle")
    with directory.install_schema() as connection:
        initialize_creation_schema(connection, directory.schema)
    install_index_schema()
    # Web is a dependent client and never installs tables itself.
    for schema in ("resource_instructions", "web_instructions"):
        instructions = portal_database(schema=schema)
        with instructions.install_schema() as connection:
            install_instruction_tables(connection)
    from management_portal.workbench_projections.store import Store as WorkbenchStore
    WorkbenchStore().install()
    if install_permissions:
        from management_portal.permission_system.engine.store import Store
        Store().install()
