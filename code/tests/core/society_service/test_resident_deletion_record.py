"""A deleted Resident is recorded in the database; its conversation and trajectory stay (decision_0f57656a2acd).

:module: lineage.service
:importance: P1
:design: decision_d19b9909a674
"""
from __future__ import annotations
from tests.support.directory_task_support import run_directory_tasks

from pathlib import Path

import pytest

from management_common.directory.cleanup_store import get_directory_cleanup_store
from management_portal.execution.agent_data.data_store import get_agent_data_store
from management_portal.society_service.lineage import graph_edits as lineage_graph_edits, resident_nodes as lineage_resident_nodes; from management_portal.society_service.resident import catalog as resident_catalog, workspace_domain as resident_workspace_domain
from management_portal.society_service.resident.workspace_storage import BINDING_FIELDS
from management_portal.resources.workspace.store import get_workspace_store
from tests.support.resident_creation_test_support import _add_created_resident_to_lineage, _append_conversation_turn, _new_session_payload, future_creation_store, resident_domain


def _persisted_bindings(store, resident_id):
    with store.database.read() as connection:
        return [dict(row) for row in connection.execute(
            "SELECT " + ",".join(BINDING_FIELDS)
            + " FROM resident_workspace_bindings WHERE resident_id=%s ORDER BY workspace_id",
            (resident_id,),
        ).fetchall()]


def _assert_deletion_ends_workspace_use(store, before, bindings_before, deletion):
    """Owned Workspaces share the deletion event; references do not own extras."""
    owned_id = before["owned_workspace_id"]
    extra_ids = [binding["workspace_id"] for binding in bindings_before]
    assert "owned_workspace_id" not in deletion
    assert owned_id not in get_workspace_store().rows([owned_id])
    assert deletion["workspace_bindings"] == []
    assert "owned_workspace" not in deletion
    assert _persisted_bindings(store, deletion["resident_id"]) == []
    workspaces = get_workspace_store().rows([owned_id, *extra_ids], include_deleted=True)
    assert (workspaces[owned_id]["deleted_at"], workspaces[owned_id]["deleted_by"]) == (
        deletion["deleted_at"], deletion["deleted_by"],
    )
    for workspace_id in extra_ids:
        assert workspaces[workspace_id]["owner_id"] != deletion["resident_id"]
        assert "deleted_at" not in workspaces[workspace_id]


@pytest.mark.parametrize("entry", ["graph_objects", "lineage_edit"])
def test_deletion_takes_conversation_lock_before_writing_rows(future_creation_store, monkeypatch, entry):
    from contextlib import contextmanager
    from management_portal.society_service import invariant_locks

    source = resident_domain.register_resident(_new_session_payload("Deletion lock order"), "sample_admin")
    lineage_id = source["lineage_id"]
    child = lineage_resident_nodes.create_lineage_resident(
        lineage_id, _new_session_payload("Deleted member"), "sample_admin",
    )["resident"]["resident_id"]
    database = resident_catalog.get_catalog().state_store.database
    lock = invariant_locks.resident_conversation_lock
    acquired = []
    depth = 0

    @contextmanager
    def observe(resident_id, **kwargs):
        nonlocal depth
        with lock(resident_id, **kwargs):
            if resident_id != child:
                yield
                return
            if not depth:
                # The transaction-scoped lock must precede removing the live identity.
                with database.read() as connection:
                    assert connection.execute("SELECT 1 FROM residents WHERE resident_id=%s", (child,)).fetchone()
                acquired.append(resident_id)
            depth += 1
            try:
                yield
            finally:
                depth -= 1

    monkeypatch.setattr(invariant_locks, "resident_conversation_lock", observe)
    if entry == "graph_objects":
        lineage_graph_edits.delete_lineage_graph_objects(lineage_id, {"resident_ids": [child]}, "sample_admin")
    else:
        lineage_graph_edits.commit_lineage_edit(lineage_id, "sample_admin", lambda body: None,
                                                reason="remove member", resident_ids=[child])
    assert child in acquired
    assert resident_catalog.get_catalog().get_historical(child)["deleted_at"]


@pytest.mark.parametrize("entry", ["ordinary", "fork"])
def test_deleting_a_resident_records_it_and_keeps_its_conversation(future_creation_store, entry):
    """删除 Resident 时数据库写入删除记录，对话与轨迹保留

    删除 Resident 后，删除记录表中有它的一行（Lineage、名称、创建者、删除时间、删除者与删除前记录），Resident 记录不再存在，对话消息与执行记录仍在数据库中；重复写入保留第一次的记录。

    :design: decision_0f57656a2acd
    :design-point:
    """
    source = resident_domain.register_resident(_new_session_payload("Deletion record"), "sample_admin")
    if entry == "fork":
        child = resident_domain.create_resident_full_context_fork(
            source["resident_id"], "sample_admin", "lineage:test:deletion-record",
            defer_backend_start=True,
        )["resident_id"]
        _add_created_resident_to_lineage(source, child)
    else:
        child = lineage_resident_nodes.create_lineage_resident(
            source["lineage_id"], _new_session_payload("Deletion member"), "sample_admin",
        )["resident"]["resident_id"]
    _append_conversation_turn(child, 0)
    store = resident_catalog.get_catalog().state_store
    before = resident_catalog.get_catalog().get(child)
    bindings_before = _persisted_bindings(store, child)
    assert not before.get("deleted_at")
    agent_data = get_agent_data_store()
    agent_before = agent_data.agent(child)
    segments_before = agent_data.sequence_segment_ids(agent_before["trace_sequence_id"])
    assert before.get("fork_mode") == ("full" if entry == "fork" else None)

    lineage_graph_edits.delete_lineage_graph_objects(
        source["lineage_id"], {"resident_ids": [child]}, "sample_admin", include_lineage=False,
    )

    with pytest.raises(KeyError):
        resident_catalog.get_catalog().get(child)
    deletion = resident_catalog.get_catalog().get_historical(child)
    assert deletion is not None
    assert (deletion["lineage_id"], deletion["deleted_by"]) == (source["lineage_id"], "sample_admin")
    assert deletion["deleted_at"] and deletion["resident_id"] == child
    assert deletion["title"] == before["title"]
    assert "backend" not in deletion and "owned_workspace" not in deletion
    _assert_deletion_ends_workspace_use(store, before, bindings_before, deletion)
    assert "workspace_path" not in deletion
    assert "default_cwd" not in deletion
    assert child not in {item["resident_id"] for item in store.residents_for_lineage(source["lineage_id"])}
    assert agent_data.agent(child) == agent_before
    assert agent_data.sequence_segment_ids(agent_before["trace_sequence_id"]) == segments_before
    assert agent_data.read_chat_messages(child)
    assert agent_data.execution(f"execution-fixture-{child}-0") is not None

    repeated = resident_workspace_domain.retry_deleted_resident(child, "sample_admin")
    assert repeated["deleted_at"] == deletion["deleted_at"]
    assert repeated["deleted_by"] == deletion["deleted_by"]
    store.remove_residents([{**deletion, "deleted_at": "2099-01-01T00:00:00Z", "deleted_by": "other"}])
    assert resident_catalog.get_catalog().get_historical(child) == deletion
    _assert_deletion_ends_workspace_use(store, before, bindings_before, deletion)


def test_removing_a_resident_requires_its_deletion_time(future_creation_store):
    """移除 Resident 必须带删除时间

    没有删除时间的记录不能从 Resident 目录中移除，Resident 保持原样，保证每个被移除的 Resident 都有删除记录。

    :design: decision_0f57656a2acd
    :design-point:
    """
    record = resident_domain.register_resident(_new_session_payload("No deletion time"), "sample_admin")
    with pytest.raises(ValueError, match="deleted_at"):
        resident_catalog.get_catalog().remove([record])
    assert resident_catalog.get_catalog().get(record["resident_id"])["resident_id"] == record["resident_id"]


def test_deletion_locks_definition_before_directory_cleanup(future_creation_store, monkeypatch):
    """删除成员与并发创建成员按同一顺序锁定团队定义和目录。"""
    import psycopg
    from management_common.directory.cleanup_store import DirectoryCleanupStore

    record = resident_domain.register_resident(_new_session_payload("Lock order"), "sample_admin")
    store = resident_catalog.get_catalog().state_store
    original = DirectoryCleanupStore.lock
    observed = []
    def observe(self, connection):
        if not observed:
            with psycopg.connect(store.database.dsn) as probe:
                with pytest.raises(psycopg.errors.LockNotAvailable):
                    probe.execute(psycopg.sql.SQL(
                        "SELECT 1 FROM {}.lineages WHERE lineage_id=%s FOR NO KEY UPDATE NOWAIT"
                    ).format(psycopg.sql.Identifier(store.database.schema)), (record["lineage_id"],))
            observed.append(True)
        return original(self, connection)
    monkeypatch.setattr(DirectoryCleanupStore, "lock", observe)
    store.remove_residents([{
        "resident_id": record["resident_id"], "deleted_at": "2026-10-08T00:00:00Z", "deleted_by": "sample_admin",
    }])
    assert observed


def test_store_deletion_retains_domain_facts_without_workspace_hydration(future_creation_store, monkeypatch):
    """删除记录保留执行设置、用量与额度等字段，读取历史时不查 Workspace 注册表

    :module: resident.identity
    :importance: P2
    :design-point:
    """
    record = resident_domain.register_resident(_new_session_payload("Retained domains"), "sample_admin")
    resident_id = record["resident_id"]
    store = resident_catalog.get_catalog().state_store
    record = store.resident_record(resident_id)
    store.put_resident_record(resident_id, {
        **record,
        "last_turn_usage": {"input_tokens": 11, "output_tokens": 7},
        "quota_reserve_override": {"binding_id": resident_id, "enabled": True, "revision": 1},
    }, commit_configuration=True)
    before = store.resident_record(resident_id)
    bindings_before = _persisted_bindings(store, resident_id)
    agent_before = get_agent_data_store().agent(resident_id)

    store.remove_residents([{
        "resident_id": resident_id, "deleted_at": "2026-10-08T00:00:00Z", "deleted_by": "sample_admin",
    }])

    with monkeypatch.context() as guarded:
        guarded.setattr(
            "management_portal.resources.registry_store.get_registry_store",
            lambda: pytest.fail("Historical Resident read accessed the Workspace registry"),
        )
        historical = store.resident_record(resident_id, include_deleted=True)
        assert store.resident_deletion(resident_id) == historical
        assert resident_catalog.get_catalog().get_historical(resident_id) == historical
    assert historical["title"] == before["title"]
    assert historical["lineage_id"] == before["lineage_id"]
    assert historical["deleted_by"] == "sample_admin"
    assert historical["deleted_at"] == "2026-10-08T00:00:00Z"
    assert {"execution_settings", "quota_reserve_override", "registration_state"}.isdisjoint(historical)
    _assert_deletion_ends_workspace_use(store, before, bindings_before, historical)
    assert "workspace_path" not in historical
    assert "default_cwd" not in historical
    assert get_agent_data_store().agent(resident_id) == agent_before
    with pytest.raises(KeyError):
        store.resident_record(resident_id)
    with pytest.raises(PermissionError, match="Cannot write or inherit from deleted identity"):
        store.put_resident_record(resident_id, before)
    assert store.resident_record(resident_id, include_deleted=True) == historical


def test_store_deletion_rejects_unknown_identity_and_rolls_back_the_batch(future_creation_store):
    """批量删除中含有不存在的 Resident 时整批回滚，已有 Resident 不被删除

    :module: resident.identity
    :importance: P2
    :design-point:
    """
    record = resident_domain.register_resident(_new_session_payload("Deletion rollback"), "sample_admin")
    resident_id = record["resident_id"]
    missing_id = "resident_ffffffffffff"
    assert resident_id < missing_id
    store = resident_catalog.get_catalog().state_store
    before = store.resident_record(resident_id)
    with pytest.raises(KeyError, match=missing_id):
        store.remove_residents([{
            "resident_id": target, "deleted_at": "2026-10-08T00:00:00Z", "deleted_by": "sample_admin",
        } for target in (resident_id, missing_id)])
    assert store.resident_record(resident_id) == before
    assert store.resident_deletion(resident_id) is None
    with pytest.raises(KeyError):
        store.resident_record(missing_id, include_deleted=True)
    assert get_workspace_store().rows([before["owned_workspace_id"]])
    assert not get_directory_cleanup_store().status(owner_id=resident_id)
    assert not get_directory_cleanup_store().status(owner_id=before["owned_workspace_id"])


@pytest.mark.parametrize("registration", ["create", "register"])
def test_resident_deletion_event_time_reaches_owned_not_independent_workspaces(
    future_creation_store, tmp_path, registration,
):
    """注销只随明确 owner；独立嵌套 Workspace 保留，私有目录异步清理。"""
    owner = resident_domain.register_resident(_new_session_payload("Deletion time owner"), "sample_admin")
    store = resident_catalog.get_catalog().state_store
    workspaces = get_workspace_store()
    owned = Path(owner["owned_workspace"]["path"])
    nested = owned.parent / "nested"
    external = tmp_path / "external"
    if registration == "register":
        nested.mkdir()
        external.mkdir()
    from management_portal.resources.workspace.creation_store import WorkspaceCreationStore
    creation = WorkspaceCreationStore()
    # A self-owned nested registration remains independent of the containing
    # Resident. Only the default and external explicitly-owned rows retire.
    register = getattr(creation, registration)
    nested_id = register(path=nested, owner_id="", actor="sample_admin", operation_id="nested-deletion")["workspace_id"]
    external_id = register(path=external, owner_id=owner["resident_id"], actor="sample_admin", operation_id="external-deletion")["workspace_id"]
    deleted_at = "2026-10-08T01:02:03.456789Z"
    store.remove_residents([{
        "resident_id": owner["resident_id"], "deleted_at": deleted_at, "deleted_by": "sample_admin",
    }])
    ids = [owner["owned_workspace_id"], external_id]
    assert not workspaces.rows(ids)
    assert workspaces.rows([nested_id])[nested_id]['workspace_id'] == nested_id
    assert store.resident_deletion(owner["resident_id"])["deleted_at"] == deleted_at
    assert all((row["deleted_at"], row["deleted_by"]) == (deleted_at, "sample_admin")
               for row in workspaces.rows(ids, include_deleted=True).values())
    assert owned.exists() and nested.exists() and external.exists()
    outcomes = run_directory_tasks(get_directory_cleanup_store())
    assert outcomes and all(job["status"] == "completed" for job in outcomes)
    assert not owned.exists() and nested.exists()
    assert not external.exists()
