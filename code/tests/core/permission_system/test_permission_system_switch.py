"""The active authorization scheme controls every Portal entry."""
from types import SimpleNamespace

from management_portal import permission_system
from tests.support.permission_test_support import enable

LINEAGE = "lineage_222222222222"


def test_admin_can_toggle_enforcement_for_signed_in_callers(monkeypatch):
    from management_portal.hatg.catalog import instruction_catalog
    from management_portal.hatg.contracts import InstructionContext, InstructionError
    import pytest

    policy = enable(monkeypatch)
    policy.users("restricted", category="intern")
    policy.deny("restricted", "@portal", "@actions")
    catalog = instruction_catalog()
    assert "SetPermissionSystemEnabled" in catalog
    assert not permission_system.allows("restricted", "UpdateExecutionSettings")
    with pytest.raises(InstructionError):
        permission_system.authorize_instruction(catalog["UpdateExecutionSettings"], {},
                                               InstructionContext(caller="restricted", entry="web"))

    policy.users("admin")
    policy.administrator("admin")
    assert permission_system.enforcement_enabled()
    with pytest.raises(PermissionError):
        permission_system.set_enforcement("restricted", False)
    assert permission_system.set_enforcement("admin", False) == {"enabled": False}
    assert not permission_system.allows("restricted", "UpdateExecutionSettings")
    assert permission_system.allows("admin", "UpdateExecutionSettings")
    assert permission_system.allows("restricted", "CreateProject")
    with pytest.raises(PermissionError):
        permission_system.authorize_instruction(catalog["CreateUser"], {},
                                               InstructionContext(caller="restricted", entry="web"))
    assert permission_system.authorize_reads(catalog["ListPortalInstances"], [{}],
        InstructionContext(caller="restricted", entry="web"))[0].code == "instruction.forbidden"
    assert not permission_system.allows("restricted", "SetPermissionSystemEnabled")
    with pytest.raises(PermissionError):
        permission_system.set_enforcement("restricted", True)
    assert permission_system.set_enforcement("admin", True) == {"enabled": True}
    assert not permission_system.allows("restricted", "UpdateExecutionSettings")


def test_the_system_tells_which_editor_instructions_the_caller_passes(monkeypatch):
    """权限系统开启时按编辑器的每个按钮报告调用者能否通过它调用的指令

    allows 按指令名给出调用者在启用中方案下能否通过：默认方案里管理员能通过方案的增删改与启用，普通 User 都不能；
    表项指令按每条表项的 r 判定，这里对所有人都答 true，由 ListPermissionEntries 的 allows 逐条作答。
    """
    permissions = enable(monkeypatch)
    try:
        permissions.users("alice", "admin")
        permissions.administrator("admin")
        admin = permission_system.manage("GetPermissionSystem", {}, actor="admin")["allows"]
        alice = permission_system.manage("GetPermissionSystem", {}, actor="alice")["allows"]
        schemes = ("CreatePermissionScheme", "UpdatePermissionScheme", "DeletePermissionScheme", "ActivatePermissionScheme")
        assert all(admin[name] for name in schemes) and not any(alice[name] for name in schemes)
        entries = ("CreatePermissionEntry", "UpdatePermissionEntry", "DeletePermissionEntry")
        assert set(admin) == {*schemes, *entries}
        assert all(admin[name] and alice[name] for name in entries)
    finally:
        permission_system.forget_implementation()


def test_switching_off_keeps_platform_management_for_administrators(monkeypatch):
    """关闭 PAR 时，业务操作放行，管理类指令和按钮仍按管理员身份判定。"""
    from tests.support.permission_test_support import Fact

    permissions = enable(monkeypatch)
    try:
        permissions.users("alice", category="intern")
        permissions.users("admin")
        permissions.administrator("admin")
        permissions.place(Fact("project", "Demo", creator="admin"))
        on_rule = permission_system.prompt_rule()
        system = lambda actor: permission_system.manage("GetPermissionSystem", {}, actor=actor)  # noqa: E731
        entries = lambda: permission_system.manage("ListPermissionEntries", {"r": "Demo", "r_scope": "ancestors"}, actor="alice")  # noqa: E731
        calls = lambda: permission_system.allows_calls("alice", "UpdateExecutionSettings", [{}, {}])  # noqa: E731
        assert system("alice")["enabled"] is True and not system("alice")["allows"]["ActivatePermissionScheme"]
        assert entries()["allows"] == {"CreatePermissionEntry": False, "DeletePermissionEntry": False}
        assert calls() == [False, False]

        assert permission_system.set_enforcement("admin", False) == {"enabled": False}
        assert system("alice")["enabled"] is False and not system("alice")["allows"]["ActivatePermissionScheme"]
        assert all(system("admin")["allows"].values())
        assert entries()["allows"] == {"CreatePermissionEntry": False, "DeletePermissionEntry": False}
        assert not any(row["allows"]["DeletePermissionEntry"] for row in entries()["entries"])
        assert calls() == [False, False]
        assert permission_system.allows_calls("alice", "UpdateProject", [{}, {}]) == [True, True]
        assert permission_system.element_decisions("alice", [("UpdateExecutionSettings", "@portal")]) == [False]
        assert permission_system.allows_calls("alice", "SetPermissionSystemEnabled", [{"enabled": True}]) == [False]
        assert permission_system.prompt_rule() == permission_system.OFF_PROMPT_RULE != on_rule

        assert permission_system.set_enforcement("admin", True) == {"enabled": True}
        assert calls() == [False, False] and permission_system.prompt_rule() == on_rule
    finally:
        permission_system.forget_implementation()


def test_listing_a_resources_entries_tells_its_grant_and_delete_buttons(monkeypatch):
    """列出某个资源的表项时，同时报告调用者能否在这个资源上写入、删除表项，以及能否修改、删除列出的每一条

    授予和删除按钮都问 CreatePermissionEntry 对 r 的要求：Project 的创建者能写入，实习用户不能。
    每条表项的 allows 按它自己的 r 作答：上级节点上的表项，创建者也不能修改或删除。
    只按主体列出时没有可判定的资源，结果不带 allows。
    """
    from tests.support.permission_test_support import Fact

    permissions = enable(monkeypatch)
    try:
        permissions.users("alice", "bob", category="intern")
        permissions.place(Fact("project", "Demo", creator="alice"))
        permissions.grant("alice", "Demo", "@full")
        listed = lambda actor: permission_system.manage("ListPermissionEntries", {"r": "Demo", "r_scope": "ancestors"}, actor=actor)  # noqa: E731
        assert listed("alice")["allows"] == {"CreatePermissionEntry": True, "DeletePermissionEntry": True}
        assert listed("bob")["allows"] == {"CreatePermissionEntry": False, "DeletePermissionEntry": False}
        rows = {(entry["r"], entry["allows"]["UpdatePermissionEntry"], entry["allows"]["DeletePermissionEntry"])
                for entry in listed("alice")["entries"]}
        assert ("Demo", True, True) in rows and ("@portal", False, False) in rows
        assert not any(entry["allows"]["DeletePermissionEntry"] for entry in listed("bob")["entries"])
        assert "allows" not in permission_system.manage("ListPermissionEntries", {"p": "alice"}, actor="alice")
    finally:
        permission_system.forget_implementation()


def test_upload_file_removal_enqueues_cleanup(monkeypatch, tmp_path):
    """附件删除走统一清理队列。"""
    from management_portal.resources.upload_files import remove_upload
    from management_common.upload.retention import created
    from management_common.directory.cleanup_store import get_directory_cleanup_store

    directory = tmp_path / "upload_abc"
    directory.mkdir()
    (directory / "attachment.txt").write_text("uploaded")
    created(directory, upload_id="upload_abc", created_at="2026-11-02T00:00:00Z")
    monkeypatch.setattr("management_portal.resources.upload_records.read_upload", lambda upload_id: {"created_by": "alice"})
    monkeypatch.setattr("management_portal.resources.upload_records.upload_directory", lambda upload_id: tmp_path / upload_id)
    assert remove_upload("upload_abc") == {"upload_id": "upload_abc", "deleted": True}
    assert directory.exists() and get_directory_cleanup_store().pending_at(directory)


def test_generating_reads_every_current_object(isolated_portal_case, monkeypatch):
    """生成权限实例时读取全部现有对象

    User、Project、Lineage、Resident 及其自有 Workspace、Family、聊天室、帖子和索引中的资源都按归属放进树里，已删除的对象不放；
    索引里同样列出的 Resident 自有 Workspace 仍放在它的 Resident 下。
    """
    from management_portal.features.chatroom import store as chatroom_store; from management_portal.features.notice_board import store as notice_store; from management_portal.permission_system.access import portal_access_control; from management_portal.resources import project_registry
    from management_portal.society_service import state_store
    from management_portal.permission_system.facts import collect_portal_facts
    from management_portal.permission_system.par import PARPermissions
    from management_portal.resources.collaboration_registry import CollaborationDescriptorStore
    from management_common.portal.database import portal_database
    from management_common.state import deletions

    resident, workspace, family = "resident_111111111111", "workspace_111111111111", "family_111111111111"
    deleted_lineage, deleted_decision = "lineage_999999999999", "decision_999999999999"
    descriptors = CollaborationDescriptorStore()
    descriptors.put({"resource_id": LINEAGE, "project_ids": ["AI员工"], "attributes": {"created_by": "alice"}})
    descriptors.put({"resource_id": deleted_lineage, "project_ids": ["AI员工"], "attributes": {"created_by": "alice"}})
    descriptors.put({"resource_id": resident, "relations": [{"kind": "lineage", "target_id": LINEAGE}],
                     "attributes": {"created_by": "alice"}})
    descriptors.put({"resource_id": family, "attributes": {"lineage_id": LINEAGE, "steward_resident_id": resident}})
    # A deletion commits the object's deletion identity; owner cleanup of its
    # descriptor and index record follows in later tasks. Until then both are
    # still stored, and neither may place the deleted object.
    portal_database(schema="resource_registry").write(lambda connection: [
        deletions.record(connection, kind, resource_id, cause="delete:fixture", deleted_by="alice")
        for kind, resource_id in (("lineage", deleted_lineage), ("decision", deleted_decision))])
    service = SimpleNamespace(
        _collaboration=descriptors,
        _index=lambda: SimpleNamespace(authorization_snapshot=lambda: {"records": [
            {"resource_id": "decision_111111111111", "resource_type": "decision", "attributes": {"project_ids": ["AI员工"]}},
            {"resource_id": deleted_decision, "resource_type": "decision", "attributes": {"project_ids": ["AI员工"]}},
            # The index also lists the Resident's own Workspace, without naming the Resident.
            {"resource_id": workspace, "resource_type": "workspace", "attributes": {"status": "active"}}]}),
    )
    # The composed Resource reader binds the account owner at startup.
    # Seed that real owner rather than replacing an already-bound function.
    for user in ("alice", "bob"):
        portal_access_control.get_portal_access_store().upsert_user(user, actor="portal")
    monkeypatch.setattr(project_registry, "load", lambda: {"projects": [{"id": "AI员工"}]})
    monkeypatch.setattr(chatroom_store, "permission_rooms", lambda *, read_only: [
        {"chatroom_id": "chatroom_111111111111", "created_by": "alice", "members": ["alice", "bob"]}])
    monkeypatch.setattr(notice_store.NoticeState, "read", lambda self, default=None: {"posts": [
        {"post_id": "notice_111111111111", "author": "bob"}]})
    owned = SimpleNamespace(fetchall=lambda: [{"resident_id": resident, "owned_workspace_id": workspace}])
    reader = SimpleNamespace(execute=lambda *args: owned)

    class Database:
        def read(self):
            from contextlib import nullcontext
            return nullcontext(reader)

    monkeypatch.setattr(state_store, "get_lineage_data_store", lambda: SimpleNamespace(database=Database()))

    facts = {fact.id: fact for fact in collect_portal_facts(service)}
    assert set(facts) == {"alice", "bob", "AI员工", LINEAGE, resident, family, "chatroom_111111111111",
                          "notice_111111111111", "decision_111111111111"}
    assert [dependent.id for dependent in facts[resident].dependents] == [workspace]
    with isolated_portal_case():
        permissions = PARPermissions()
        report = permissions.regenerate(facts.values())
        assert report["scheme_id"] == "default" and not permissions.stale_builtin()
        paths = permissions.store.paths("R", [workspace, "decision_111111111111", "notice_111111111111", "personal_space:bob"])
        assert paths[workspace] == ["@portal", "@projects", "AI员工", LINEAGE, resident, workspace]
        assert paths["decision_111111111111"][-2] == "AI员工"
        assert paths["notice_111111111111"][-2] == "@public"
        assert paths["personal_space:bob"] == ["@portal", "@personal", "personal_space:bob"]
