"""Shared test fixtures for retention consumers."""

from management_common.directory_retention import RetentionStore


def artifact(path):
    from management_common.directory_paths import cleanup_location
    store = RetentionStore()
    with store.database.read() as connection:
        return dict(connection.execute(f'SELECT * FROM {store.table} WHERE location=%s',
                                       (cleanup_location(path),)).fetchone())
