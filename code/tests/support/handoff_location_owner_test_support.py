"""Shared test fixtures for handoff location owner."""
from tests.support.directory_task_support import run_directory_tasks

from pathlib import Path
from management_common.directory.move_store import DirectoryMoveStore
from management_portal.society_service import directory_relocation
from management_portal.resources.workspace.store import get_workspace_store
from management_portal.society_service.lineage import handoffs as lineage_handoffs
from management_portal.society_service.state_store import get_lineage_data_store
from tests.support.handoff_directory_creation_test_support import draft


def existing(lineage_store, tmp_path, method):
    lid, handoff, resident, source = draft(lineage_store, tmp_path, method)
    lineage_handoffs.execute_handoff(lid, handoff['id'], 'sample_admin')
    # Writer completion is persisted when the execution lease exits.
    h = lineage_handoffs.get_handoff(lid, handoff['id'], 'sample_admin')['handoff']
    item = h['items'][0]
    wid = item['target']['workspace_id']
    store = get_workspace_store()
    row = store.rows([wid])[wid]
    assert row['owner_id'] == lid
    old = tmp_path / 'old-copy'
    DirectoryMoveStore().move(Path(row['path']), old, owner_id=row['owner_id'], actor='sample_admin',
        terminate=lambda _: None, database=get_lineage_data_store().database,
        update=directory_relocation.relocate_nested, dependencies=directory_relocation.reconcile_dependencies)
    run_directory_tasks(DirectoryMoveStore().cleanup)
    row = store.rows([wid])[wid]
    args = dict(workspace_id=wid, expected_version=row['updated_at'], expected_owner=lid,
                expected_path=row['path'], operation_id='test-existing-move')
    return lid, h, item, resident, source, args
