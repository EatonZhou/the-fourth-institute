"""Shared test fixtures for directory move workspace readers."""

from tests.support.runtime_configuration_support import configure_runtime
from uuid import uuid4
import pytest
from management_common.portal.database import portal_database


@pytest.fixture
def database(monkeypatch):
    configure_runtime(database_namespace='move_read_' + uuid4().hex[:10])
    database = portal_database(schema='workspace')
    with database.install_schema() as connection:
        connection.execute('''CREATE TABLE workspaces (
            workspace_id text PRIMARY KEY, owner_id text NOT NULL, path text NOT NULL,
            updated_at timestamptz NOT NULL DEFAULT now()
        )''')
    from management_portal.resources.workspace import store as workspace_store
    monkeypatch.setattr(workspace_store, 'get_workspace_store',
                        lambda: pytest.fail('reader initialized a WorkspaceStore'))
    yield database
    database.write(lambda conn: conn.execute(f'DROP SCHEMA "{database.schema}" CASCADE'))
    database.close()


def insert(database, wid, path, *, owned_by=None, deleted=False):
    with database.transaction() as conn:
        conn.execute('INSERT INTO workspaces(workspace_id,owner_id,path) VALUES (%s,%s,%s)',
                     (wid, owned_by or wid, str(path)))
        if deleted:
            conn.execute('DELETE FROM workspaces WHERE workspace_id=%s', (wid,))
