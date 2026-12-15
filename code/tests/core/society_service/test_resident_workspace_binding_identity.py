"""
:module: resident.identity
"""
from tests.support.resident_lifecycle_operations_test_support import due_sql

from tests.support.resident_creation_test_support import future_creation_store as resident_creation_store  # noqa: F401 - fixture dependencies
from tests.support.resident_workspace_binding_identity_test_support import future_creation_store
from management_portal.society_service.resident.lifecycle import ResidentLifecycleOperations
from pathlib import Path

import pytest

from management_portal.society_service.resident import domain as resident_domain, lifecycle_steps_domain as resident_lifecycle_steps_domain
from management_portal.society_service.resident import record_domain as resident_record_domain
from tests.support.resident_creation_test_support import _new_session_payload


from management_portal.society_service.resident import workspace_domain as resident_workspace_domain



def test_update_workspace_inputs_persists_replacement_and_removal(future_creation_store, tmp_path):
    """更新 workspace_paths 会替换或清空引用 Workspace，保留的绑定和自有 Workspace 不变"""
    paths = [tmp_path / name for name in ("one", "two", "three")]
    for path in paths:
        path.mkdir()
    payload = _new_session_payload("Workspace update")
    payload["workspace_paths"] = list(map(str, paths[:2]))
    record = resident_domain.register_resident(payload, "sample_admin")
    rid = record["resident_id"]
    owned = record["owned_workspace"]
    retained = next(b for b in record["workspace_bindings"] if b["path"] == str(paths[1]))
    resident_workspace_domain.update_resident_record(rid, {"workspace_paths": list(map(str, paths[1:]))}, "sample_admin")
    current = resident_record_domain.find_resident(rid)
    assert current["owned_workspace"] == owned
    assert set(current["workspace_paths"]) == set(map(str, paths[1:]))
    assert next(b for b in current["workspace_bindings"] if b["path"] == str(paths[1])) == retained
    resident_workspace_domain.update_resident_record(rid, {"workspace_paths": []}, "sample_admin")
    current = resident_record_domain.find_resident(rid)
    assert current["workspace_bindings"] == []
    assert current["owned_workspace"] == owned


def test_catalog_rejects_symlinked_default_workspace_path(
    future_creation_store: Path,
    tmp_path: Path,
) -> None:
    """自有 Workspace 路径经符号链接指向时被视为无效，保存被拒绝"""
    record = resident_domain.register_resident(
        _new_session_payload("Canonical owned workspace validation"), "sample_admin"
    )
    resident_id = record["resident_id"]
    lineage_root = Path(record["workspace_path"])
    alias_root = tmp_path / "lineage-alias"
    alias_root.symlink_to(lineage_root, target_is_directory=True)
    alias_workspace = alias_root / "residents" / resident_id / "workspace"
    damaged = resident_record_domain.find_resident(resident_id)
    damaged["owned_workspace"]["path"] = str(alias_workspace)
    damaged["default_cwd"] = str(alias_workspace)
    with pytest.raises(ValueError, match="Workspace path must be canonical"):
        resident_record_domain.resident_default_cwd_path(damaged)
    with pytest.raises(ValueError, match="Workspace"):
        resident_record_domain.save_resident_record(damaged)


def test_reference_workspace_ids_remain_unique_after_removal(
    future_creation_store: Path,
    tmp_path: Path,
) -> None:
    """移除引用 Workspace 后再添加，新绑定的 ID 不与旧 ID 重复，其余绑定的 ID 不变"""
    record = resident_domain.register_resident(
        _new_session_payload("Workspace root identity"), "sample_admin"
    )
    resident_id = record["resident_id"]
    directories = [tmp_path / name for name in ("first", "second", "third")]
    for directory in directories:
        directory.mkdir()
    for directory in directories[:2]:
        resident_domain.add_resident_reference_workspace(
            resident_id, str(directory), "sample_admin"
        )
    before = resident_record_domain.find_resident(resident_id)
    first = next(
        binding for binding in before["workspace_bindings"]
        if binding["path"] == str(directories[0])
    )
    second = next(
        binding for binding in before["workspace_bindings"]
        if binding["path"] == str(directories[1])
    )
    resident_domain.remove_resident_reference_workspace(
        resident_id, "sample_admin", workspace_path=str(directories[0])
    )
    resident_domain.add_resident_reference_workspace(
        resident_id, str(directories[2]), "sample_admin"
    )
    after = resident_record_domain.find_resident(resident_id)
    bindings = after["workspace_bindings"]
    root_ids = [binding["workspace_id"] for binding in bindings]
    assert len(root_ids) == len(set(root_ids))
    third = next(binding for binding in bindings if binding["path"] == str(directories[2]))
    assert third["workspace_id"] != first["workspace_id"]
    retained_second = next(binding for binding in bindings if binding["path"] == str(directories[1]))
    assert retained_second["workspace_id"] == second["workspace_id"]
    assert second["workspace_id"] != third["workspace_id"]
    assert next(root for root in resident_record_domain.resident_workspace_roots(after)
                if root["workspace_id"] == third["workspace_id"])["path"] == str(directories[2])
    removed = resident_domain.remove_resident_reference_workspace(
        resident_id, "sample_admin", workspace_id=third["workspace_id"]
    )
    assert removed["path"] == str(directories[2])
    final = resident_record_domain.find_resident(resident_id)
    assert any(binding["workspace_id"] == second["workspace_id"] and binding["path"] == str(directories[1]) for binding in final["workspace_bindings"])
    assert final["default_cwd"] == record["default_cwd"]
    assert all(directory.is_dir() for directory in directories)


@pytest.fixture()
def reference_workspace_mutation(future_creation_store: Path, tmp_path: Path, request):
    record = resident_domain.register_resident(
        _new_session_payload("Workspace document commit"), "sample_admin"
    )
    resident_id = record["resident_id"]
    directory = tmp_path / "reference"
    directory.mkdir()
    if request.param == "remove":
        resident_domain.add_resident_reference_workspace(
            resident_id, str(directory), "sample_admin"
        )

    def mutate():
        if request.param == "add":
            return resident_domain.add_resident_reference_workspace(
                resident_id, str(directory), "sample_admin"
            )
        return resident_domain.remove_resident_reference_workspace(
            resident_id, "sample_admin", workspace_path=str(directory)
        )

    document = Path(resident_record_domain.resident_folder_path(record)) / "workspaces.md"
    return resident_id, document, mutate


@pytest.mark.parametrize("reference_workspace_mutation", ["add", "remove"], indirect=True)
def test_workspace_document_does_not_change_when_canonical_save_fails(
    reference_workspace_mutation, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """添加或移除引用 Workspace 时记录保存失败，workspaces.md 与记录都不变"""
    resident_id, document, mutate = reference_workspace_mutation
    before_record = resident_record_domain.find_resident(resident_id)
    before_document = document.read_bytes()

    def fail_save(record):
        raise RuntimeError("injected canonical save failure")

    monkeypatch.setattr(resident_record_domain, "save_resident_record", fail_save)
    with pytest.raises(RuntimeError, match="injected canonical save failure"):
        mutate()
    assert document.read_bytes() == before_document
    assert resident_record_domain.find_resident(resident_id) == before_record
    assert not resident_record_domain.lifecycle_operations().pending(resident_id)


@pytest.mark.parametrize("reference_workspace_mutation", ["add", "remove"], indirect=True)
def test_workspace_document_failure_recovers_from_committed_bindings(
    reference_workspace_mutation, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """workspaces.md 写入失败时绑定照常提交，之后由生命周期操作按最新绑定补写"""
    resident_id, document, mutate = reference_workspace_mutation
    before_record = resident_record_domain.find_resident(resident_id)
    before_document = document.read_bytes()
    refresh = resident_workspace_domain.refresh_resident_workspace_document

    def fail_projection(record):
        assert resident_record_domain.find_resident(resident_id)["workspace_bindings"] == record["workspace_bindings"]
        raise OSError("injected document failure")

    with monkeypatch.context() as patch:
        patch.setattr(resident_workspace_domain, "refresh_resident_workspace_document", fail_projection)
        result = mutate()
    assert result["workspace_document_pending"] is True
    assert document.read_bytes() == before_document
    current = resident_record_domain.find_resident(resident_id)
    assert current["workspace_bindings"] != before_record["workspace_bindings"]
    operations = resident_record_domain.lifecycle_operations()
    assert operations.pending(resident_id)
    current["workspace_bindings"][0]["purpose"] = "Recovery reads the latest binding"
    resident_record_domain.save_resident_record(current)
    operations.store.database.write(lambda connection: connection.execute(
        due_sql(),
        (result["operation_id"],),
    ))
    refreshed = []

    def observe_projection(record):
        refreshed.append(record["workspace_bindings"])
        refresh(record)

    monkeypatch.setattr(resident_workspace_domain, "refresh_resident_workspace_document", observe_projection)
    assert operations.run(result["operation_id"], resident_lifecycle_steps_domain.apply_resident_lifecycle_step) == resident_id
    assert refreshed == [current["workspace_bindings"]]
    assert not operations.pending(resident_id)
    assert document.read_bytes() != before_document


@pytest.mark.parametrize("reference_workspace_mutation", ["add", "remove"], indirect=True)
def test_workspace_binding_and_projection_request_commit_together(
    reference_workspace_mutation, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Workspace 绑定变更与文档刷新任务一起提交，任务登记失败时绑定也不变"""
    resident_id, document, mutate = reference_workspace_mutation
    before_record = resident_record_domain.find_resident(resident_id)
    before_document = document.read_bytes()

    def fail_enqueue(self, target_id, steps):
        raise RuntimeError("injected projection enqueue failure")

    monkeypatch.setattr(ResidentLifecycleOperations, "enqueue", fail_enqueue)
    with pytest.raises(RuntimeError, match="injected projection enqueue failure"):
        mutate()
    assert resident_record_domain.find_resident(resident_id) == before_record
    assert document.read_bytes() == before_document


def test_workspace_document_flush_does_not_exclude_unrelated_registrations(
    future_creation_store, monkeypatch,
):
    """工作区说明落盘允许独立路径登记，同时阻止同路径替换和整体清理。"""
    import psycopg
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    from management_common.directory.paths import lexical_path

    record = resident_domain.register_resident(_new_session_payload("Workspace flush"), "sample_admin")
    record = resident_record_domain.find_resident(record["resident_id"])
    folder = lexical_path(resident_record_domain.resident_folder_path(record))
    queue = get_directory_cleanup_store()
    calls = []
    with psycopg.connect(queue.database.dsn, autocommit=True) as observer:
        def available(function, suffix):
            return observer.execute(
                f"SELECT {function}(hashtextextended(%s,0))",
                (queue.lock_namespace + suffix,),
            ).fetchone()[0]

        original = resident_workspace_domain.os.fsync

        def flush(fd):
            assert available("pg_try_advisory_xact_lock_shared", ":paths")
            assert not available("pg_try_advisory_xact_lock", ":paths")
            assert not available("pg_try_advisory_xact_lock", ":registration-location:" + folder.as_posix().casefold())
            calls.append(fd)
            original(fd)

        with monkeypatch.context() as patch:
            patch.setattr(resident_workspace_domain.os, "fsync", flush)
            resident_workspace_domain.refresh_resident_workspace_document(record)
        assert calls and available("pg_try_advisory_xact_lock", ":paths")
