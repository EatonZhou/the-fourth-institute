from management_common.directory.cleanup_store import DirectoryCleanupStore
from management_common.portal.database import portal_database
from scripts import retire_unregistered_identity_folders as retire
from tests.support.directory_fixture_support import directory_owners
from tests.support.directory_task_support import run_directory_tasks


def test_reviewed_inode_is_required_and_removal_is_resumable(directory_owners):
    db = portal_database(schema="society")
    queue = DirectoryCleanupStore()
    lineage = retire.portal_path("lineages") / "lineage_00000000a100"
    path = lineage / "residents" / "resident_00000000a101"
    path.mkdir(parents=True)
    (path / "workspace").mkdir()
    rows = retire.inventory(db, queue)
    item = next(row for row in rows if row["id"] == path.name)
    assert next(row for row in rows if row["id"] == lineage.name)["defer"]
    assert item["cause"] is None
    previous = path.with_name("temporary")
    path.rename(previous)
    path.mkdir()
    import pytest
    with pytest.raises(ValueError, match="inode changed"):
        retire.apply_manifest(db, queue, [item])
    path.rmdir()
    previous.rename(path)
    receipt, = retire.apply_manifest(db, queue, [item])
    assert path.is_dir()
    assert retire.apply_manifest(db, queue, [item])[0]["cleanup_id"] == receipt["cleanup_id"]
    run_directory_tasks(queue, cleanup_id=receipt["cleanup_id"])
    assert not path.exists()
    assert retire.apply_manifest(db, queue, [item])[0]["state"] == "succeeded"
    lineage_item = next(row for row in retire.inventory(db, queue) if row["id"] == lineage.name)
    assert "defer" not in lineage_item
