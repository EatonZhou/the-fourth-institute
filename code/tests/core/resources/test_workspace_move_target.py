"""The online and offline move target uses the registered Project location.

:module: platform.core
"""
from tests.support.runtime_configuration_support import configure_runtime, configure_service_mode, configure_socket, configure_option
from management_common.runtime_configuration import configuration
from pathlib import Path
import json
from uuid import uuid4

import psycopg
import pytest

from management_common.portal.database import portal_database
from management_portal.resources import directory_move_owner as owner

WID = 'workspace_123456789abc'


@pytest.fixture
def registry(monkeypatch, tmp_path):
    configure_runtime(database_namespace='move_target_' + uuid4().hex[:10])
    database = portal_database(schema='resource_registry')
    with database.install_schema() as connection:
        connection.execute('''CREATE TABLE registry_documents (
            collection text, document_id text, document_json jsonb,
            PRIMARY KEY(collection,document_id))''')
        connection.execute('CREATE TABLE deleted_identities (resource_id text PRIMARY KEY)')
    from management_portal.resources import project_registry
    from management_portal.resources import registry_store
    monkeypatch.setattr(project_registry, 'load', lambda: pytest.fail('cached/writing Project load'))
    monkeypatch.setattr(registry_store, 'get_registry_store', lambda: pytest.fail('Store initialization'))
    put(database, [{'id':'Named', 'path':str(tmp_path / 'different-registered-root')}])
    yield database
    database.write(lambda conn: conn.execute(f'DROP SCHEMA "{database.schema}" CASCADE'))
    database.close()


def _project_document(projects):
    return {
        'schema_version': 1,
        'projects': [{**project, 'directory': {'owner_id': project['id']}} for project in projects],
    }


def put(database, projects):
    document = _project_document(projects)
    database.write(lambda conn: conn.execute(
        "INSERT INTO registry_documents VALUES ('project_registry','projects',%s) "
        'ON CONFLICT(collection,document_id) DO UPDATE SET document_json=EXCLUDED.document_json',
        (json.dumps(document),)))


def test_target_uses_actual_project_location_readonly(registry, tmp_path):
    with registry.readonly_snapshot() as conn:
        assert owner.workspace_move_target('Named', WID, connection=conn) == (
            tmp_path / 'different-registered-root' / 'workspaces' / WID)


def test_target_expands_registered_area_reference(registry):
    from management_portal.resources.project_registry import runtime_path
    put(registry, [{'id':'Named','path':'projects:Actual'}])
    with registry.readonly_snapshot() as conn:
        assert owner.workspace_move_target('Named', WID, connection=conn) == runtime_path('projects:Actual') / 'workspaces' / WID


@pytest.mark.parametrize('wid', ['../escape', 'repo_123456789abc', 'workspace_bad', ' workspace_123456789abc'])
def test_invalid_workspace_id_rejected(wid):
    with pytest.raises(ValueError):
        owner.workspace_move_target('Named', wid, connection=None)


def test_project_absent_or_tombstoned_is_not_a_destination(registry):
    with registry.readonly_snapshot() as conn:
        with pytest.raises(KeyError):
            owner.workspace_move_target('Missing', WID, connection=conn)
    registry.write(lambda conn: conn.execute("INSERT INTO deleted_identities VALUES ('Named')"))
    with registry.readonly_snapshot() as conn:
        with pytest.raises(KeyError):
            owner.workspace_move_target('Named', WID, connection=conn)


@pytest.mark.parametrize('projects', [
    [{'id':'Named','path':''}],
    [{'id':'Named','path':'relative/path'}],
    [{'id':'Named','path':'/'}],
    [{'id':'Named','path':'/one'},{'id':'Named','path':'/two'}],
])
def test_invalid_or_ambiguous_project_location_rejected(registry, projects):
    put(registry, projects)
    with registry.readonly_snapshot() as conn:
        if len(projects) > 1:
            reason = 'Move target Project is ambiguous'
        elif projects[0]['path'] == 'relative/path':
            reason = 'Path must be absolute and canonical'
        else:
            reason = 'Move target Project requires an absolute registered directory'
        with pytest.raises(ValueError, match=reason):
            owner.workspace_move_target('Named', WID, connection=conn)


def test_target_observes_callers_uncommitted_project_change(registry, tmp_path):
    with pytest.raises(RuntimeError, match='rollback'):
        with registry.transaction() as conn:
            doc = _project_document([{'id': 'Named', 'path': str(tmp_path / 'new')}])
            conn.execute('UPDATE registry_documents SET document_json=%s', (json.dumps(doc),))
            assert owner.workspace_move_target('Named', WID, connection=conn) == tmp_path/'new'/'workspaces'/WID
            raise RuntimeError('rollback')


def test_missing_registry_errors_without_initialization(registry):
    registry.write(lambda conn: conn.execute('DROP TABLE registry_documents'))
    with pytest.raises(psycopg.errors.UndefinedTable):
        with registry.readonly_snapshot() as conn:
            owner.workspace_move_target('Named', WID, connection=conn)
