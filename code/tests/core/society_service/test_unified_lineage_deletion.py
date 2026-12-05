""":importance: P2

:module: lineage.service
"""
from __future__ import annotations
from tests.support.directory_task_support import run_directory_tasks
from tests.support.directory_fixture_support import directory_owners  # noqa: F401
from management_portal.society_service.resident import backend as resident_backend
from management_portal.society_service.resident import catalog as resident_catalog

from tests.support.society_service_test_support import install_resource_boundary

from pathlib import Path

import pytest

from management_portal.society_service import changes, invariant_locks; from management_portal.society_service.lineage import graph_edits as lineage_graph_edits, lifecycle as lineage_lifecycle, reads as lineage_reads, state as lineage_state; from management_portal.society_service.resident import conversation_stream as resident_conversation_stream, domain as resident_domain, lifecycle_steps_domain as resident_lifecycle_steps_domain, lineage as resident_lineage, record_domain as resident_record_domain
from management_portal.society_service.resident import workspace_domain as resident_workspace_domain


LINEAGE_ID = "lineage_111111111111"
ROOT_ID = "resident_111111111111"
PEER_ID = "resident_222222222222"


from management_portal.society_service.resident import lifecycle_domain as resident_lifecycle_domain, runtime_domain as resident_runtime_domain, session_backend_domain as resident_session_backend_domain
from management_portal.society_service.lineage import aggregate as lineage_aggregate
from tests.support.execution_layer_test_support import bind_test_execution_owner
from tests.support.instance_test_support import lineage_folders

@pytest.fixture()
def deletion_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    request,
) -> tuple[Path, dict[str, dict]]:
    data_root = tmp_path / "portal_lineages"
    monkeypatch.setattr(lineage_aggregate, "DATA_ROOT", data_root)
    lineage_folders(monkeypatch, data_root / "lineages")
    bind_test_execution_owner(tmp_path, monkeypatch, request)
    resource_records = install_resource_boundary(monkeypatch)
    from management_portal.society_service.resident import workspace_domain as resident_workspace_domain
    from management_portal.society_service.domain_ports import execution_port
    # Deleted Residents' quota overrides are forgotten in the Execution store.
    monkeypatch.setattr(execution_port, "forget_binding_quota_overrides", lambda binding_ids: {"removed": 0})
    monkeypatch.setattr(
        resident_workspace_domain,
        "project_info_for_workspace",
        lambda _record, _workspace: {},
    )
    return data_root, resource_records


def _resident_record(resident_id: str, folder: Path) -> dict:
    workspace_id = f"workspace_{resident_id.removeprefix('resident_')}"
    workspace_path = folder / "residents" / resident_id / "workspace"
    return {
        "resident_id": resident_id,
        "backend": "codex",
        "registration_state": "ready",
        "lineage_id": LINEAGE_ID,
        "folder_schema": "lineage-folder-v3",
        "workspace_path": str(folder),
        "owned_workspace_id": workspace_id,
        "owned_workspace": {"workspace_id": workspace_id, "path": str(workspace_path)},
        "workspace_bindings": [],
        "title": resident_id,
    }


def _write_resident_facts(records: list[dict]) -> None:
    for record in records:
        resident_record_domain.save_resident_record(record)
    lineage_graph_edits.update_lineage(
        LINEAGE_ID,
        {
            **lineage_aggregate.read_lineage(LINEAGE_ID, actor="sample_admin"),
            "leader_resident_id": ROOT_ID,
        },
        "sample_admin",
    )


def _write_lineage(folder: Path) -> None:
    assert folder == lineage_state._lineage_dir(LINEAGE_ID)
    with lineage_aggregate.lineage_scope(LINEAGE_ID):
        lineage_lifecycle._create_lineage_in_scope(
            {
                "title": "统一删除",
                # Membership is published by _write_resident_facts; graph attributes
                # must not introduce a second, temporarily foreign member list.
                "nodes": [],
                "edges": [],
            },
            "sample_admin",
            LINEAGE_ID,
        )


def test_resident_backend_release_is_recovered_outside_state_locks(
    deletion_store: tuple[Path, dict[str, dict]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Resident 后端会话释放在状态锁之外执行，并删除会话绑定"""
    record = {
        "resident_id": PEER_ID,
        "lineage_id": LINEAGE_ID,
        "kind": "other",
        "provider": "codex",
    }
    submitted: list[dict] = []
    monkeypatch.setattr(
        resident_backend,
        "execution_provider",
        lambda _record: "codex",
    )
    monkeypatch.setattr(
        resident_backend,
        "execution_binding_id",
        lambda _record: f"resident:{PEER_ID}",
    )
    binding = {"backend_route_id": "zero", "provider_session_ref": "release-fixture"}

    def session_record(_record, *, expected_binding=None):
        assert expected_binding is None or expected_binding == binding
        return dict(binding)

    monkeypatch.setattr(resident_backend, "session_record", session_record)
    monkeypatch.setattr(
        resident_runtime_domain,
        "resident_working_directory",
        lambda _record: Path("/tmp/resident-release-regression"),
    )
    def release_session(**kwargs):
        assert not invariant_locks.lock_held()
        submitted.append(dict(kwargs))
        return {}

    monkeypatch.setattr(resident_session_backend_domain, "run_backend_session_operation", release_session)
    deleted = []
    monkeypatch.setattr(
        resident_backend,
        "delete_session_identity",
        lambda record, *, expected_provider_session_ref: deleted.append((record["resident_id"], expected_provider_session_ref)),
    )

    with invariant_locks.lineage_scope(LINEAGE_ID):
        operation_id = resident_record_domain.lifecycle_operations().enqueue(
            PEER_ID, [resident_lifecycle_domain.resident_release_step(record, "sample_admin")],
        )
        assert submitted == []

    assert resident_domain.resume_resident_lifecycle_operation(operation_id)
    assert len(submitted) == 1
    assert submitted[0]["operation"] == "release"
    assert submitted[0]["operation_id"] == f"{operation_id}:0"
    assert submitted[0]["runtime_options"]["delete_binding_on_release"] is True
    assert submitted[0]["backend_route_id"] == binding["backend_route_id"]
    assert deleted == [(PEER_ID, binding["provider_session_ref"])]


@pytest.mark.usefixtures("directory_owners")
def test_lineage_page_delete_uses_resident_aggregate_delete(
    deletion_store: tuple[Path, dict[str, dict]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """删除 Lineage 时逐个删除其 Resident 并保留历史记录，Workspace 一并标记删除"""
    data_root, resource_records = deletion_store
    folder = data_root / "lineages" / LINEAGE_ID
    _write_lineage(folder)
    records = [
        _resident_record(ROOT_ID, folder),
        _resident_record(PEER_ID, folder),
    ]
    _write_resident_facts(records)

    relay_store = resident_catalog.get_catalog().state_store.family_relays
    relay_store.register_continue(LINEAGE_ID, ROOT_ID, "queued")
    relay_store.register_continue(LINEAGE_ID, PEER_ID, "pending")

    from management_portal.execution.agent_data.data_store import get_agent_data_store
    agents = {record["resident_id"]: get_agent_data_store().agent(record["resident_id"]) for record in records}

    def reject_global_scan() -> list[dict]:
        pytest.fail("Deleting one Lineage must not enumerate other Residents")

    with monkeypatch.context() as scoped_patch:
        scoped_patch.setattr(resident_lineage, "all", reject_global_scan)
        with changes.collect_changes() as recorded_changes:
            result = lineage_lifecycle.delete_lineage(LINEAGE_ID, "sample_admin")

    assert not relay_store.get(LINEAGE_ID, ROOT_ID)
    assert not relay_store.get(LINEAGE_ID, PEER_ID)
    assert resident_lineage.all() == []
    assert result["deleted_resident_ids"] == [ROOT_ID, PEER_ID]
    assert folder.exists(), "Filesystem cleanup follows the identity commit"
    for operation_id in resident_domain.ready_resident_lifecycle_operations():
        assert resident_domain.resume_resident_lifecycle_operation(operation_id)
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    run_directory_tasks(get_directory_cleanup_store())
    assert not folder.exists()
    assert "recoverable_path" not in result
    for resident_id, agent in agents.items():
        historical = resident_catalog.get_catalog().get_historical(resident_id)
        assert historical["deleted_at"] and historical["deleted_by"] == "sample_admin"
        assert historical["lineage_id"] == LINEAGE_ID
        assert "workspace_path" not in historical
        assert get_agent_data_store().agent(resident_id) == agent
        with pytest.raises(KeyError):
            resident_catalog.get_catalog().get(resident_id)
        assert resident_workspace_domain.retry_deleted_resident(resident_id, "sample_admin")["deleted_at"] == historical["deleted_at"]
    assert lineage_reads.list_lineages("sample_admin")["lineages"] == []
    assert resource_records[LINEAGE_ID]["status"] == "deleted"
    state_store = resident_catalog.get_catalog().state_store
    assert not state_store.resident_resource_projection_pending(ROOT_ID)
    assert not state_store.resident_resource_projection_pending(PEER_ID)
    # Workspace lifecycle lives in the Workspace store.
    from management_portal.resources.workspace.store import get_workspace_store
    workspaces = get_workspace_store().descriptors(
        ["workspace_111111111111", "workspace_222222222222"],
    )
    assert {workspace_id: item["status"] for workspace_id, item in workspaces.items()} == {
        "workspace_111111111111": "deleted",
        "workspace_222222222222": "deleted",
    }
    assert {
        (domain, resource_id, scope)
        for domain, resource_id, scope, _payload in recorded_changes
    } == {
        ("resident", ROOT_ID, "identity"),
        ("resident", PEER_ID, "identity"),
        ("lineage", LINEAGE_ID, ""),
    }


@pytest.mark.usefixtures("directory_owners")
def test_lineage_deletion_projection_precedes_blocked_provider_release(
    deletion_store: tuple[Path, dict[str, dict]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Provider 释放受阻时 Lineage 仍先标记为已删除，文件夹保留到释放完成"""
    data_root, resource_records = deletion_store
    folder = data_root / "lineages" / LINEAGE_ID
    _write_lineage(folder)
    _write_resident_facts([_resident_record(ROOT_ID, folder)])
    from management_common.state import deletions
    from management_common.tasks import store as tasks
    from management_portal.society_service.resident import retirement
    monkeypatch.setattr(resident_workspace_domain.resident_backend, "session_record",
                        lambda record: {"provider_session_ref": "captured-session"})
    lineage_lifecycle.delete_lineage(LINEAGE_ID, "sample_admin")
    store = resident_catalog.get_catalog().state_store
    with store.database.read() as c:
        marker = deletions.get(c, "resident", ROOT_ID)
        job = c.execute(f"SELECT payload FROM {tasks.schema()}.tasks WHERE kind='deletion-cleanup.society' "
                        "AND task_id=%s", (marker["cause"],)).fetchone()
        assert deletions.get(c, "lineage", LINEAGE_ID)["cause"] == marker["cause"]
    objects = [o for o in job["payload"]["objects"] if o["kind"] == "resident"]
    def blocked_release(operation_id, effect):
        assert effect["binding"]["provider_session_ref"] == "captured-session"
        assert operation_id == marker["cause"] + ":" + ROOT_ID
        raise TimeoutError("Provider release is unavailable")

    monkeypatch.setattr(retirement, "release_binding", blocked_release)
    with pytest.raises(TimeoutError, match="Provider release is unavailable"):
        deletions.cleanup_routes()["SocietyService:resident"].handler(objects, marker["cause"])
    assert folder.exists()
    assert lineage_reads.list_lineages("sample_admin")["lineages"] == []


@pytest.mark.usefixtures("directory_owners")
@pytest.mark.parametrize("actor", ["sample_admin", ROOT_ID, PEER_ID])
def test_nonleader_resident_delete_removes_its_lineage_projection(
    deletion_store: tuple[Path, dict[str, dict]],
    actor: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """删除非 Leader 的 Resident 时从 Lineage 图移除节点并删除其文件夹，Lineage 保持有效"""
    data_root, resource_records = deletion_store
    folder = data_root / "lineages" / LINEAGE_ID
    _write_lineage(folder)
    records = [
        _resident_record(ROOT_ID, folder),
        _resident_record(PEER_ID, folder),
    ]
    _write_resident_facts(records)
    resident_conversation_stream.get_repository().set_state(
        PEER_ID,
        {
            "work_state": "idle",
            "active_message_id": "",
            "queued_count": 0,
            "intake_state": "open",
        },
    )

    before = lineage_aggregate.read_lineage(LINEAGE_ID, actor="sample_admin")
    lineage_lifecycle.update_lineage_metadata(LINEAGE_ID, {
        "expected_revision": before["revision"],
    }, "sample_admin")
    relays = resident_catalog.get_catalog().state_store.family_relays
    relays.register_continue(LINEAGE_ID, PEER_ID, "continue")
    with relays.transaction(LINEAGE_ID, ROOT_ID) as ledger:
        ledger["links"] = {"abandoned": {"resident_id": PEER_ID, "message_id": "m"}}
        ledger["continuations"] = {"unrelated": {"previous_round": None}}
    result = _delete_member(PEER_ID, actor)
    assert not relays.get(LINEAGE_ID, PEER_ID)
    assert relays.get(LINEAGE_ID, ROOT_ID) == {"continuations": {"unrelated": {"previous_round": None}}}

    lineage = lineage_aggregate.read_lineage(LINEAGE_ID, actor="sample_admin")
    assert [node["id"] for node in lineage["nodes"]] == [ROOT_ID]
    assert {
        item["resident_id"]
        for item in resident_lineage.all()
    } == {ROOT_ID}
    assert result["deleted_resident_ids"] == [PEER_ID]
    assert result["leader_changed"] is False
    historical = resident_catalog.get_catalog().get_historical(PEER_ID)
    assert historical["deleted_at"] and historical["deleted_by"] == actor
    # The automatic-run identity passes to a remaining Resident (decision_d19b9909a674).
    assert "runtime_principal_id" not in lineage
    state_database = (
        resident_catalog.get_catalog().state_store.database
    )
    with state_database.read() as connection:
        assert connection.execute(
            'SELECT COUNT(*) FROM conversation_states WHERE resident_id = %s',
            (PEER_ID,),
        ).fetchone()[0] == 1
    # The Resident's folder is removed, not archived (decision_d19b9909a674).
    assert not (folder / "residents" / PEER_ID).exists()
    assert resource_records[LINEAGE_ID]["status"] == "active"
    assert resource_records[PEER_ID]["status"] == "deleted"
    assert not resident_catalog.get_catalog().state_store.resident_resource_projection_pending(
        PEER_ID
    )
    with pytest.raises(PermissionError, match="不属于目标 Lineage"):
        lineage_state.authorize_lineage_resident_principal(
            LINEAGE_ID,
            PEER_ID,
        )


def test_lineage_delete_terminates_work_before_committing_identity(
    deletion_store: tuple[Path, dict[str, dict]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """终止成员工作失败时不提交删除；不能把运行中当作永久拒绝删除。"""
    data_root, resource_records = deletion_store
    folder = data_root / "lineages" / LINEAGE_ID
    _write_lineage(folder)
    records = [
        _resident_record(ROOT_ID, folder),
        _resident_record(PEER_ID, folder),
    ]
    _write_resident_facts(records)
    def cannot_terminate(record):
        if record['resident_id'] == PEER_ID:
            raise RuntimeError('termination not confirmed')
    monkeypatch.setattr(resident_lifecycle_domain, 'terminate_resident_work', cannot_terminate)
    with pytest.raises(RuntimeError, match='termination not confirmed'):
        lineage_lifecycle.delete_lineage(LINEAGE_ID, "sample_admin")

    assert {
        item["resident_id"]
        for item in resident_lineage.all()
    } == {ROOT_ID, PEER_ID}
    assert folder.is_dir()
    assert resource_records[LINEAGE_ID]["status"] == "active"


@pytest.mark.usefixtures("directory_owners")
def test_lineage_cleanup_failure_preserves_deleted_identity_and_retryable_files(
    deletion_store: tuple[Path, dict[str, dict]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """删除 Lineage 后文件清理失败时身份仍为已删除，文件留待重试清理"""
    data_root, resource_records = deletion_store
    folder = data_root / "lineages" / LINEAGE_ID
    _write_lineage(folder)
    _write_resident_facts([_resident_record(ROOT_ID, folder)])
    result = lineage_lifecycle.delete_lineage(LINEAGE_ID, "sample_admin")
    operation_id, = resident_domain.ready_resident_lifecycle_operations()
    assert resident_domain.resume_resident_lifecycle_operation(operation_id)
    from management_common.directory import cleanup_store as directory_cleanup_store
    cleanup = directory_cleanup_store.get_directory_cleanup_store()
    with monkeypatch.context() as failure:
        failure.setattr(directory_cleanup_store, "remove_path",
                        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("remove failed")))
        attempts = run_directory_tasks(cleanup)
        assert attempts and all(item['status'] == 'retry' for item in attempts)
    assert folder.is_dir()
    assert resident_lineage.all() == []
    assert resource_records[LINEAGE_ID]["status"] == "deleted"
    assert all('remove failed' in item['last_error'] for item in cleanup.status())
    cleanup.database.write(lambda connection: connection.execute(
        f"""UPDATE {cleanup.tasks} SET next_attempt_at=to_timestamp(0) WHERE task_id IN (SELECT cleanup_id FROM {cleanup.rows}) AND ended_at IS NULL""",
    ))
    run_directory_tasks(cleanup)
    assert not folder.exists()


@pytest.mark.usefixtures("directory_owners")
def test_lineage_cleanup_removes_results_an_agent_sealed_read_only(
    deletion_store: tuple[Path, dict[str, dict]],
) -> None:
    """删除 Lineage 时移除 Agent 设为只读的结果目录

    Agent 用 chmod -R a-w 封存的结果目录仍归 Portal 用户所有；删除 Lineage 时恢复属主权限后移除整个文件夹，删除操作不会因 Permission denied 一直重试。

    :importance: P1
    :design: decision_d19b9909a674
    """
    data_root, _resource_records = deletion_store
    folder = data_root / "lineages" / LINEAGE_ID
    _write_lineage(folder)
    _write_resident_facts([_resident_record(ROOT_ID, folder)])
    # An Agent sealed its results with `chmod -R a-w`; the Portal's user still owns them.
    sealed = folder / "residents" / ROOT_ID / "workspace" / "results"
    sealed.mkdir(parents=True)
    (sealed / "result.json").write_text("{}", encoding="utf-8")
    for path in (sealed / "result.json", sealed):
        path.chmod(0o555)
    lineage_lifecycle.delete_lineage(LINEAGE_ID, "sample_admin")
    operation_id, = resident_domain.ready_resident_lifecycle_operations()
    assert resident_domain.resume_resident_lifecycle_operation(operation_id)
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    run_directory_tasks(get_directory_cleanup_store())
    assert not folder.exists()
    assert resident_record_domain.lifecycle_operations().health() == {"pending": 0, "failed": 0, "last_error": ""}


@pytest.mark.usefixtures("directory_owners")
def test_lineage_delete_rolls_back_every_authority_when_catalog_commit_fails(
    deletion_store: tuple[Path, dict[str, dict]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lineage 目录提交失败时删除整体回滚，成员、文件和资源状态不变"""
    data_root, resource_records = deletion_store
    folder = data_root / "lineages" / LINEAGE_ID
    _write_lineage(folder)
    _write_resident_facts([
        _resident_record(ROOT_ID, folder),
        _resident_record(PEER_ID, folder),
    ])
    catalog = lineage_aggregate.lineage_catalog_store()
    monkeypatch.setattr(
        catalog,
        "remove",
        lambda _lineage_id, **kwargs: (_ for _ in ()).throw(
            OSError("catalog commit failed")
        ),
    )

    with pytest.raises(OSError, match="catalog commit failed"):
        lineage_lifecycle.delete_lineage(LINEAGE_ID, "sample_admin")

    assert folder.is_dir()
    assert resource_records[LINEAGE_ID]["status"] == "active"
    assert {
        item["resident_id"]
        for item in resident_lineage.all()
    } == {ROOT_ID, PEER_ID}
    assert lineage_aggregate.read_lineage(
        LINEAGE_ID,
        actor="sample_admin",
    )["lineage_id"] == LINEAGE_ID


def _delete_member(resident_id: str, actor: str) -> dict:
    """Delete one member the way DeleteResident does."""
    return lineage_graph_edits.delete_lineage_graph_objects(
        LINEAGE_ID, {"resident_ids": [resident_id]}, actor, include_lineage=False,
    )


def test_resident_delete_does_not_publish_a_rolled_back_graph(
    deletion_store: tuple[Path, dict[str, dict]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Resident 删除提交失败回滚时，不发布 Lineage 图的变更"""
    data_root, _resource_records = deletion_store
    folder = data_root / "lineages" / LINEAGE_ID
    _write_lineage(folder)
    _write_resident_facts([
        _resident_record(ROOT_ID, folder),
        _resident_record(PEER_ID, folder),
    ])
    peer_folder = folder / "residents" / PEER_ID
    peer_folder.mkdir(parents=True, exist_ok=True)
    catalog = resident_catalog.get_catalog()
    monkeypatch.setattr(
        catalog,
        "remove",
        lambda _resident_ids: (_ for _ in ()).throw(
            OSError("resident commit failed")
        ),
    )
    published: list[str] = []
    monkeypatch.setattr(
        lineage_state,
        "_sync_lineage_resource_identity",
        lambda lineage: published.append(str(lineage.get("lineage_id") or "")),
    )

    with pytest.raises(OSError, match="resident commit failed"):
        _delete_member(PEER_ID, "sample_admin")

    assert published == []
    assert peer_folder.is_dir()
    assert {
        item["resident_id"]
        for item in resident_lineage.all()
    } == {ROOT_ID, PEER_ID}
    assert {
        node["id"]
        for node in lineage_aggregate.read_lineage(
            LINEAGE_ID,
            actor="sample_admin",
        )["nodes"]
    } == {ROOT_ID, PEER_ID}
