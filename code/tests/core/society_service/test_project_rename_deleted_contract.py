"""Rename follows current Workspace references while preserving deletion facts.

:module: workflow.project
"""
import pytest

from management_common.directory.cleanup_store import DirectoryCleanupStore

from management_portal.society_service.resident import workspace_registration
from management_portal.resources import project_rename
from management_portal.society_service import directory_relocation, resource_client
from management_portal.society_service.project_domain import ProjectExecutionControl
from management_portal.society_service.state_store import LineageDataStore
from management_portal.resources.workspace.store import WorkspaceStore
from tests.support.permission_test_support import permissions  # noqa: F401
from tests.support.project_rename_test_support import _Residents, world


ACTIVE = "resident_111111111111"
DELETED = "resident_222222222222"
ORPHAN = "resident_333333333333"
WORKSPACE = "workspace_111111111111"
OWNED = "workspace_444444444444"
LINEAGE = "lineage_111111111111"


@pytest.fixture
def identities(world, monkeypatch):
    store = LineageDataStore()
    workspaces = WorkspaceStore()
    workspaces.ensure(WORKSPACE, str(world["old_root"] / "src"))
    workspaces.ensure(OWNED, str(world["old_root"] / "resident/workspace"))
    for suffix in ("222222222222", "333333333333"):
        wid = "workspace_" + suffix
        workspaces.ensure(wid, str(world["old_root"] / suffix))
    with store.database.transaction() as connection:
        DirectoryCleanupStore().lock(connection)
        from management_common.directory.dependencies import prepare_write, replace
        from management_portal.society_service.directory_owner import (
            record_lineage_directory, record_resident_directory,
        )
        prepare_write(connection)
        connection.execute(
            "INSERT INTO lineages (lineage_id,title,project_id,leader_resident_id,revision,layout_revision,created_by) VALUES (%s,%s,%s,%s,1,1,%s)",
            (LINEAGE, "Old", "Old", ACTIVE, "sample_admin"),
        )
        connection.execute("INSERT INTO project_lineage_entries VALUES ('Old',%s)", (LINEAGE,))
        for ordinal, (rid, wid, deleted) in enumerate((
            (ACTIVE, WORKSPACE, False),
            (DELETED, "workspace_222222222222", True),
            (ORPHAN, "workspace_333333333333", True),
        )):
            connection.execute(
                "INSERT INTO residents(resident_id,title,description,deleted_at,deleted_by,historical_project_id,owned_workspace_id) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                (rid, "Old", f"Work in {world['old_root']}/src",
                 "2026-10-08T00:00:00Z" if deleted else None,
                 "sample_admin" if deleted else None, "Old" if deleted else None, None if deleted else OWNED),
            )
            connection.execute(
                "INSERT INTO resident_workspace_bindings VALUES (%s,%s,%s)",
                (rid, wid, "task files"),
            )
            if rid != ORPHAN:
                # A stale graph row must not make a deleted identity runnable.
                connection.execute("INSERT INTO lineage_nodes(node_id,lineage_id,node_type) VALUES (%s,%s,'resident')",
                                   (rid, LINEAGE))
            if deleted:
                replace(connection, 'identity', rid, [])
            else:
                record_resident_directory(connection, rid, LINEAGE)
        record_lineage_directory(connection, LINEAGE, 'Old')
        # Establish links while active, then retire through the Workspace owner.
        # Retirement removes usage bindings; identity and Workspace deletion
        # facts remain available for the rename isolation assertions.
        for suffix in ("222222222222", "333333333333"):
            workspaces.mark_deleted("workspace_" + suffix, deleted_at="2026-10-08T00:00:00Z",
                                    deleted_by="sample_admin", connection=connection)
    original_paths = workspace_registration.registered_paths
    calls = []

    def current_paths(ids, *, connection=None, include_deleted=False):
        ids = list(ids)
        assert set(ids) <= {WORKSPACE, OWNED}, "Deleted Workspaces must not be required"
        calls.append(ids)
        return original_paths(ids, connection=connection, include_deleted=include_deleted)

    monkeypatch.setattr(workspace_registration, "registered_paths", current_paths)
    return world, store, calls


def test_rename_affected_identities_exclude_deleted_graph_and_bindings(identities):
    """项目重命名仅选取存活身份及当前 Workspace 绑定

    :design: decision_6591e7793116
    :design-point:
    """
    world, store, calls = identities
    change = project_rename.plan("Old", "New")
    assert ProjectExecutionControl('alice').affected_residents(change) == [ACTIVE]
    assert len(calls) == 1 and set(calls[0]) == {WORKSPACE, OWNED}
    assert not (world["old_root"] / "src").exists()
    from psycopg.errors import CheckViolation
    with pytest.raises(CheckViolation, match="workspace_retired"):
        with store.database.transaction() as connection:
            DirectoryCleanupStore().lock(connection)
            connection.execute("INSERT INTO resident_workspace_bindings VALUES (%s,%s,%s)",
                               (ACTIVE, "workspace_222222222222", "must reject"))
    with store.database.snapshot() as connection:
        assert [tuple(row) for row in connection.execute(
            "SELECT resident_id,workspace_id FROM resident_workspace_bindings",
        ).fetchall()] == [(ACTIVE, WORKSPACE)]


def test_rename_preserves_deletion_project_facts_and_never_hydrates_history(identities):
    """项目重命名保留已删除身份的历史项目和路径

    :design: decision_6591e7793116
    :design-point:
    """
    world, store, calls = identities
    change = project_rename.plan("Old", "New")

    def historical_rows():
        with store.database.snapshot() as connection:
            return [tuple(row) for row in connection.execute(
                "SELECT * FROM residents WHERE deleted_at IS NOT NULL ORDER BY resident_id",
            ).fetchall()]

    before = historical_rows()
    workspaces = WorkspaceStore()
    original_workspaces = workspaces.rows([WORKSPACE, OWNED, "workspace_222222222222"], include_deleted=True)
    plan = directory_relocation.rewrite_project_database(change, project_rename.Rewriter(change), apply=False)
    assert plan.tables["lineage.lineages"] == 1
    assert historical_rows() == before
    control = _Residents()
    result = project_rename.rename_project("Old", "New", "alice", execution_control=control)
    assert result["resident_ids"] == [ACTIVE]
    assert control.calls == []
    assert historical_rows() == before
    assert not (world["new_root"] / "src").exists()
    with store.database.snapshot() as connection:
        assert tuple(connection.execute(
            "SELECT title,description FROM residents WHERE resident_id=%s", (ACTIVE,),
        ).fetchone()) == ("Old", f"Work in {world['old_root']}/src")  # User text is not a path registry.
        for rid in (DELETED, ORPHAN):
            assert tuple(connection.execute(
                "SELECT title,description,historical_project_id FROM residents WHERE resident_id=%s", (rid,),
            ).fetchone()) == ("Old", f"Work in {world['old_root']}/src", "Old")
        assert connection.execute("SELECT project_id FROM lineages WHERE lineage_id=%s", (LINEAGE,)).fetchone()[0] == "New"
        assert connection.execute("SELECT project_id FROM project_lineage_entries WHERE lineage_id=%s", (LINEAGE,)).fetchone()[0] == "New"
        assert connection.execute("SELECT title FROM lineages WHERE lineage_id=%s", (LINEAGE,)).fetchone()[0] == "Old"
        assert [tuple(row) for row in connection.execute(
            "SELECT resident_id,workspace_id FROM resident_workspace_bindings",
        ).fetchall()] == [(ACTIVE, WORKSPACE)]
    assert len(calls) == 2 and all(set(ids) == {WORKSPACE, OWNED} for ids in calls)
    after = workspaces.rows(original_workspaces, include_deleted=True)
    assert after["workspace_222222222222"] == original_workspaces["workspace_222222222222"]
    for wid in (WORKSPACE, OWNED):
        assert after[wid]["updated_at"] > original_workspaces[wid]["updated_at"]
        assert after[wid]["path"].startswith(str(world["new_root"]) + "/")


def test_rename_finds_owned_workspace_even_without_membership_or_extra_binding(identities):
    """项目重命名可通过自有 Workspace 找到无成员关系的 Resident"""
    world, store, calls = identities
    with store.database.transaction() as connection:
        DirectoryCleanupStore().lock(connection)
        connection.execute("DELETE FROM lineage_nodes WHERE node_id=%s", (ACTIVE,))
        connection.execute("DELETE FROM resident_workspace_bindings WHERE resident_id=%s", (ACTIVE,))
    change = project_rename.plan("Old", "New")
    assert ProjectExecutionControl('alice').affected_residents(change) == [ACTIVE]
    assert calls == [[OWNED]]


def test_rename_refreshes_discovery_links_from_canonical_owner_without_editing_text(identities):
    world,store,_calls=identities
    from management_portal.society_service.business_fact_views import read_records
    from management_portal.resources.registry_store import get_registry_store
    from management_portal.resources.collaboration_registry import CollaborationDescriptorStore
    records=read_records([ACTIVE,LINEAGE])
    resident=resource_client._resident_resource_projection(records[ACTIVE])['descriptor']
    lineage=resource_client._lineage_resource_projection(records[LINEAGE])['descriptor']
    registry=get_registry_store()
    with registry.writer('resident','lineage','domain_live_sources') as writer:
        writer.put('resident',ACTIVE,resident)
        writer.put('lineage',LINEAGE,lineage)
        writer.put('domain_live_sources',ACTIVE,resident)
    reader=CollaborationDescriptorStore()
    indexed=[{'resource_id': ACTIVE, 'resource_type': 'resident'}, {'resource_id': LINEAGE, 'resource_type': 'lineage'}]
    assert reader.attributes_for_records(indexed)[ACTIVE]['project_ids']==['Old']
    change=project_rename.plan('Old','New')
    preview=directory_relocation.rewrite_project_database(change,project_rename.Rewriter(change),apply=False)
    assert preview.registry['resident']=={ACTIVE} and preview.registry['lineage']=={LINEAGE}
    project_rename.rename_project('Old','New','alice',execution_control=_Residents())
    assert reader.attributes_for_records(indexed)[ACTIVE]['project_ids']==['New']
    for rid,kind,original in ((ACTIVE,'resident',resident),(LINEAGE,'lineage',lineage)):
        current=reader.get(rid)
        assert current['project_ids']==['New']
        assert current['title']==original['title']=='Old'
        assert current['summary']==original['summary']
    assert registry.get('domain_live_sources',ACTIVE)==resident
    assert reader.get(ACTIVE)['attributes']['principal_hierarchy']==resident['attributes']['principal_hierarchy']
