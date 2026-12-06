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


def test_old_layout_aliases_get_one_deletion_record_and_each_folder_is_removed(directory_owners):
    from management_common.state import deletions
    db = portal_database(schema="society")
    queue = DirectoryCleanupStore()
    folders = []
    for container in ("old_run_a", "old_run_b"):
        root = retire.portal_path("lineages") / container
        (root / "residents" / "resident_agent_0a1b2c").mkdir(parents=True)
        (root / "lineage.json").write_text("{}")
        folders.append(root / "residents" / "resident_agent_0a1b2c")
    items = [row for row in retire.inventory(db, queue) if row["id"] == "resident_agent_0a1b2c"]
    assert len(items) == 2 and not any("defer" in item for item in items)
    receipts = retire.apply_manifest(db, queue, items)
    assert [receipt["state"] for receipt in receipts] == ["queued", "queued"]
    with db.readonly_snapshot() as conn:
        assert deletions.get(conn, "resident", "resident_agent_0a1b2c")["cause"] == "retire-orphan-identity:resident_agent_0a1b2c"
    for receipt in receipts:
        run_directory_tasks(queue, cleanup_id=receipt["cleanup_id"])
    assert not any(path.exists() for path in folders)
    assert all((path.parent.parent / "lineage.json").is_file() for path in folders)
