"""Install directory storage once all owners are available."""
from .cleanup_store import (
    DirectoryCleanupStore, initialize_directory_schema, install_cleanup_indexes, install_cleanup_guard,
)


def install_directory_storage():
    """Install directory owners before ResourceService accepts work.

    Only current structures and guards are installed. Dependency rows, dirty
    evidence and readiness belong to the explicit full-owner bootstrap and
    are never rebuilt or certified by ordinary service startup.
    """
    from . import dependencies as deps
    from .move_store import initialize_move_schema
    from .retention import RetentionStore
    from ..owned_path_deletion import OwnedPathDeletionStore
    from ..resource.lifecycle import LifecycleStore

    queue = DirectoryCleanupStore()
    with queue.database.install_schema() as connection:
        initialize_directory_schema(connection, queue.database.schema)
        install_cleanup_indexes(connection)
        initialize_move_schema(connection, queue.database.schema)
        deps.initialize(connection)
        install_cleanup_guard(connection)
        deps.install_claim_guard(connection, table=queue.reservations, kind='reservation', key='operation_id')
    RetentionStore().install()
    LifecycleStore().install()
    OwnedPathDeletionStore().install()
