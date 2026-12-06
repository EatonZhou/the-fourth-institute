"""DeleteProject: a project and everything in it (decision_6591e7793116, plan decision 9).

:module: workflow.project
"""

from __future__ import annotations
from tests.support.directory_task_support import run_directory_tasks

from tests.support.project_deletion_test_support import _configure_project
from pathlib import Path

import pytest
import yaml

from management_portal.society_service import project_domain
from tests.support.resident_creation_test_support import future_creation_store, _new_session_payload, resident_domain




def test_a_project_with_content_is_deleted_with_its_lineages_residents_and_files(monkeypatch, tmp_path):
    """删除项目同时清除所属 Lineage、Resident 和文件"""
    ordinary, principal = ["lineage_aaaaaaaaaaaa", "lineage_bbbbbbbbbbbb"], ["lineage_cccccccccccc"]
    project_root, registry, archive, deleted = _configure_project(
        monkeypatch, tmp_path, lineages=(ordinary, principal),
    )
    result = project_domain.delete_project("Example", "alice")
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    assert project_root.exists()
    run_directory_tasks(get_directory_cleanup_store())
    # Ordinary Lineages first, the Project-level Lineage last.
    assert deleted == [*ordinary, *principal]
    assert result["lineage_ids"] == [*ordinary, *principal]
    assert result["resident_ids"] == [item.replace("lineage_", "resident_") for item in [*ordinary, *principal]]
    # Files are deleted directly; only the audit record remains.
    assert not project_root.exists()
    assert "deleted_path" not in result
    assert yaml.safe_load(registry.read_text(encoding="utf-8"))["projects"] == []
    from management_portal.resources.registry_store import get_registry_store
    from management_portal.resources import project_deletion_effects as effects
    entry = effects.receipt_for_actor('Example', 'alice')
    assert entry['project_id'] == 'Example'
    assert entry['lineage_ids'] == [*ordinary, *principal]


def test_unknown_projects_and_anonymous_callers_are_refused(monkeypatch, tmp_path):
    """删除项目拒绝未知项目和匿名调用者"""
    _configure_project(monkeypatch, tmp_path)
    with pytest.raises(KeyError):
        project_domain.delete_project("Missing", "alice")
    with pytest.raises(ValueError):
        project_domain.delete_project("Example", "")


def test_created_project_deletion_cascades_external_bindings_before_file_cleanup(monkeypatch, tmp_path, future_creation_store):
    """A surviving reader cannot retain an owner's deleted directory or registration."""
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    from management_portal.resources.workspace.store import get_workspace_store
    from management_portal.society_service.resident import catalog as resident_catalog
    root, _, _, _ = _configure_project(monkeypatch, tmp_path)
    workspaces = get_workspace_store()
    workspaces.ensure('workspace_cccccccccccc', str(root))
    # Use the identity owner so the reader and its directory dependencies are
    # valid with installed writer fences, irrespective of earlier test order.
    resident = resident_domain.register_resident(_new_session_payload('Reader'), 'sample_admin')
    reader_id = resident['resident_id']
    reader_workspace = resident['owned_workspace_id']
    reader = Path(resident['owned_workspace']['path'])
    store = resident_catalog.get_catalog().state_store
    query = ('SELECT workspace_id,purpose FROM resident_workspace_bindings '
             'WHERE resident_id=%s ORDER BY workspace_id')
    with store.database.read() as connection:
        original_bindings = connection.execute(query, (reader_id,)).fetchall()
    resident_domain.add_resident_reference_workspace(reader_id, str(root), 'sample_admin')

    project_domain.delete_project('Example', 'alice')
    from tests.support.project_deletion_test_support import finish_project_cleanup
    finish_project_cleanup('Example', monkeypatch)

    assert root.exists()
    assert not workspaces.rows(['workspace_cccccccccccc'])
    assert workspaces.rows([reader_workspace])
    with store.database.read() as connection:
        assert not connection.execute(
            'SELECT 1 FROM resident_workspace_bindings WHERE workspace_id=%s',
            ('workspace_cccccccccccc',),
        ).fetchone()
        assert connection.execute(query, (reader_id,)).fetchall() == original_bindings
        assert connection.execute('SELECT resident_id FROM residents WHERE resident_id=%s',
                                  (reader_id,)).fetchone()[0] == reader_id
        from management_common.state import deletions
        assert deletions.get(connection, 'resident', reader_id) is None
    run_directory_tasks(get_directory_cleanup_store())
    assert not root.exists()
    assert reader.is_dir()
