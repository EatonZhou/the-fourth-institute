"""Read-only real/native path intersection for Workspace move planning.

:module: platform.core
"""
import pytest
import psycopg

from management_portal.resources import directory_move_owner as owner
from tests.support.directory_move_workspace_readers_test_support import database, insert  # noqa: F401


def test_all_live_parent_equal_children_are_returned(database, tmp_path):
    root = tmp_path / 'root'
    locations = [tmp_path, root, root / 'child', root / 'child' / 'deep',
                 tmp_path / 'root-other', tmp_path / 'sibling']
    ids = [f'workspace_{i:012x}' for i in range(len(locations))]
    for i, path in enumerate(locations):
        insert(database, ids[i], path, owned_by='lineage_111111111111' if i == 2 else None)
    insert(database, 'workspace_ffffffffffff', root, deleted=True)
    with database.readonly_snapshot() as conn:
        result = owner.overlapping_workspaces(root, connection=conn)
    assert [r['workspace_id'] for r in result] == ids[:4]
    assert [r['path'] for r in result] == [str(p) for p in locations[:4]]
    assert result[2]['owner_id'] == 'lineage_111111111111'
    assert all(set(r) == {'workspace_id', 'owner_id', 'updated_at', 'path'} for r in result)
    assert all(isinstance(r['updated_at'], str) and r['updated_at'].endswith('Z') for r in result)


def test_symlink_aliases_retain_all_identities_and_registered_paths(database, tmp_path):
    real = tmp_path / 'real'
    real.mkdir()
    alias = tmp_path / 'alias'
    alias.symlink_to(real, target_is_directory=True)
    first, second = 'workspace_111111111111', 'workspace_222222222222'
    insert(database, first, real / 'nested')
    insert(database, second, alias / 'nested')
    with database.readonly_snapshot() as conn:
        result = owner.overlapping_workspaces(alias, connection=conn)
    assert {r['workspace_id']:r['path'] for r in result} == {
        first:str(real / 'nested'), second:str(alias / 'nested')}


@pytest.mark.parametrize('sensitive,expected', [(True,False), (False,True)])
def test_native_case_policy_applies_after_realpath(database, tmp_path, monkeypatch, sensitive, expected):
    from management_common.directory import paths as directory_paths
    insert(database, 'workspace_111111111111', tmp_path / 'Case' / 'child')
    monkeypatch.setattr(directory_paths, '_directory_case_sensitive', lambda _: sensitive)
    with database.readonly_snapshot() as conn:
        result = owner.overlapping_workspaces(tmp_path / 'case', connection=conn)
    assert bool(result) is expected


def test_caller_transaction_changes_are_visible_and_rollback(database, tmp_path):
    wid = 'workspace_111111111111'
    with pytest.raises(RuntimeError, match='rollback'):
        with database.transaction() as conn:
            conn.execute('INSERT INTO workspaces(workspace_id,owner_id,path) VALUES (%s,%s,%s)',
                         (wid,wid,str(tmp_path / 'child')))
            assert owner.overlapping_workspaces(tmp_path, connection=conn)[0]['workspace_id'] == wid
            raise RuntimeError('rollback')
    with database.readonly_snapshot() as conn:
        assert owner.overlapping_workspaces(tmp_path, connection=conn) == []


def test_missing_schema_evidence_is_not_an_empty_result(database, tmp_path):
    database.write(lambda conn: conn.execute('DROP TABLE workspaces'))
    with pytest.raises(psycopg.errors.UndefinedTable):
        with database.readonly_snapshot() as conn:
            owner.overlapping_workspaces(tmp_path, connection=conn)
    with database.readonly_snapshot() as conn:
        assert conn.execute('SELECT to_regclass(%s)', (database.schema+'.workspaces',)).fetchone()[0] is None


@pytest.mark.parametrize('path', ['', 'relative/path'])
def test_invalid_input_does_not_query(path):
    with pytest.raises(ValueError):
        owner.overlapping_workspaces(path, connection=None)
