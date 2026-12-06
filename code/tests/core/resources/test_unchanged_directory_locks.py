"""Unchanged path observations must not acquire the instance-wide path lock.

:module: platform.core
"""
import pytest
from management_portal.resources.workspace.store import get_workspace_store
from management_portal.resources.directory.registrations import register_owned, unregister_owned
from management_common.directory.cleanup_store import get_directory_cleanup_store


def test_unchanged_workspace_avoids_lock_but_mutations_keep_it(tmp_path, monkeypatch):
    store = get_workspace_store()
    wid = 'workspace_814b042cd123'
    path = str(tmp_path / 'work')
    store.ensure(wid, path)
    def blocked(*args, **kw): raise RuntimeError('global path lock reached')
    monkeypatch.setattr(store.cleanup, 'lock', blocked)
    assert store.ensure(wid, path) == wid
    with pytest.raises(RuntimeError, match='global path lock'):
        store.ensure(wid, str(tmp_path / 'other'), move=True)
    with pytest.raises(RuntimeError, match='global path lock'):
        store.ensure('workspace_814b042cd124', str(tmp_path / 'new'))
    monkeypatch.undo()
    with store.database.transaction() as c:
        store.mark_deleted(wid, deleted_at="2026-10-01T00:00:00Z", deleted_by="owner", connection=c)
    with pytest.raises(PermissionError, match='deleted identity'):
        store.ensure(wid, path)


def test_known_scan_avoids_lock_and_cannot_revive_deleted_owner(tmp_path, monkeypatch):
    rid = 'article_814b042cd123'
    path = tmp_path / 'owner'
    registered = register_owned('knowledge', rid, [path])
    queue = get_directory_cleanup_store()
    new_path = tmp_path / 'new'
    def reject_global(*args, **kw):
        pytest.fail('a scan with known paths must not take the global lock')
    def reject_registration(connection, paths):
        assert set(paths) == {new_path}
        raise RuntimeError('registration path lock reached')
    with monkeypatch.context() as patch:
        patch.setattr(queue, 'lock', reject_global)
        patch.setattr(queue, 'lock_registration_paths', reject_registration)
        assert register_owned('knowledge', rid, [path], scanning=True) == registered
        assert register_owned('knowledge', rid, [tmp_path / 'moved'], scanning=True) is None
        with pytest.raises(RuntimeError, match='registration path lock reached'):
            register_owned('knowledge', 'article_814b042cd124', [new_path], scanning=True)
    unregister_owned('knowledge', rid)
    assert register_owned('knowledge', rid, [path], scanning=True) is None
