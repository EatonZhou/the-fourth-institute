"""Read-only resource-owner boundary used by offline relocation planners.

:module: platform.core
"""
from tests.cases.runtime_configuration_support import configure_runtime, configure_service_mode, configure_socket, configure_option
from management_common.runtime_configuration import configuration
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

from management_common.portal_database import portal_database
from management_portal import directory_move_owner as owner


@pytest.fixture
def database(monkeypatch):
    configure_runtime(database_namespace='move_read_' + uuid4().hex[:10])
    database = portal_database(schema='workspace')
    database.write(lambda conn: conn.execute('''CREATE TABLE workspaces (
        workspace_id text PRIMARY KEY, owner_id text NOT NULL, path text NOT NULL,
        updated_at timestamptz NOT NULL DEFAULT now(), deleted_at timestamptz
    )'''))
    from management_portal.resources import workspace_store
    monkeypatch.setattr(workspace_store, 'get_workspace_store',
                        lambda: pytest.fail('reader initialized a WorkspaceStore'))
    yield database
    database.write(lambda conn: conn.execute(f'DROP SCHEMA "{database.schema}" CASCADE'))
    database.close()


def insert(database, wid, path, *, owned_by=None, deleted=False):
    database.write(lambda conn: conn.execute(
        'INSERT INTO workspaces(workspace_id,owner_id,path,deleted_at) VALUES (%s,%s,%s,%s)',
        (wid, owned_by or wid, str(path), '2026-01-01T00:00:00Z' if deleted else None)))


def test_exact_live_self_owned_root_is_selected_readonly(database, tmp_path):
    wid = 'workspace_111111111111'
    insert(database, wid, tmp_path)
    insert(database, 'workspace_222222222222', tmp_path / 'child')
    insert(database, 'workspace_333333333333', tmp_path, deleted=True)
    with database.readonly_snapshot() as conn:
        result = owner.independent_workspace_at(tmp_path, connection=conn)
        assert result == dict(conn.execute(
            'SELECT workspace_id,owner_id,updated_at,path FROM workspaces WHERE workspace_id=%s',
            (wid,)).fetchone()) | {'updated_at': result['updated_at']}
        assert isinstance(result['updated_at'], str)
        assert result['updated_at'].endswith('Z')


@pytest.mark.parametrize('invalid', ['', 'relative/path', '/'])
def test_invalid_root_rejected_before_sql(invalid):
    with pytest.raises(ValueError):
        owner.independent_workspace_at(invalid, connection=None)


def test_absent_deleted_or_domain_owned_root_is_not_independent(database, tmp_path):
    insert(database, 'workspace_111111111111', tmp_path / 'deleted', deleted=True)
    insert(database, 'workspace_222222222222', tmp_path / 'owned', owned_by='lineage_111111111111')
    with database.readonly_snapshot() as conn:
        for path in ('absent', 'deleted', 'owned'):
            with pytest.raises(ValueError):
                owner.independent_workspace_at(tmp_path / path, connection=conn)


def test_real_path_aliases_cannot_hide_ambiguous_identity(database, tmp_path):
    real = tmp_path / 'real'
    real.mkdir()
    alias = tmp_path / 'alias'
    alias.symlink_to(real, target_is_directory=True)
    insert(database, 'workspace_111111111111', real)
    with database.readonly_snapshot() as conn:
        assert owner.independent_workspace_at(alias, connection=conn)['path'] == str(real)
    insert(database, 'workspace_222222222222', alias, owned_by='lineage_111111111111')
    with database.readonly_snapshot() as conn:
        with pytest.raises(ValueError):
            owner.independent_workspace_at(real, connection=conn)


def test_paths_omit_deleted_missing_and_deduplicate_ids(database, tmp_path):
    from management_common.instance_locations import located_path
    live, deleted = 'workspace_111111111111', 'workspace_222222222222'
    insert(database, live, 'projects:ReadOnly/materials')
    insert(database, deleted, tmp_path / 'deleted', deleted=True)
    with database.readonly_snapshot() as conn:
        assert owner.workspace_paths([live, deleted, live, 'workspace_333333333333'], connection=conn) == {
            live: located_path('projects:ReadOnly/materials')}
        assert owner.workspace_paths([], connection=conn) == {}


def test_reader_uses_callers_uncommitted_transaction(database, tmp_path):
    wid = 'workspace_111111111111'
    with pytest.raises(RuntimeError, match='rollback'):
        with database.transaction() as conn:
            conn.execute('INSERT INTO workspaces(workspace_id,owner_id,path) VALUES (%s,%s,%s)',
                         (wid, wid, str(tmp_path)))
            assert owner.workspace_paths([wid], connection=conn) == {wid: str(tmp_path)}
            assert owner.independent_workspace_at(tmp_path, connection=conn)['workspace_id'] == wid
            raise RuntimeError('rollback')
    with database.readonly_snapshot() as conn:
        assert owner.workspace_paths([wid], connection=conn) == {}


@pytest.mark.parametrize('reader', ['paths', 'root'])
def test_missing_table_is_error_without_installation(database, tmp_path, reader):
    database.write(lambda conn: conn.execute('DROP TABLE workspaces'))
    with pytest.raises(psycopg.errors.UndefinedTable):
        with database.readonly_snapshot() as conn:
            if reader == 'paths':
                owner.workspace_paths([], connection=conn)
            else:
                owner.independent_workspace_at(tmp_path, connection=conn)
    with database.readonly_snapshot() as conn:
        assert conn.execute('SELECT to_regclass(%s)', (database.schema + '.workspaces',)).fetchone()[0] is None
