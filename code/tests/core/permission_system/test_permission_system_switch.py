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
    monkeypatch.setattr(project_registry, "projects", lambda: [{"id": "AI员工"}])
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


def test_button_permissions_share_one_read_and_match_individual_calls(monkeypatch):
    """按钮保持各自的参数与拒绝结果，批次外修改权限立即生效。"""
    from unittest.mock import patch

    policy = enable(monkeypatch)
    policy.users("alice", "admin")
    policy.administrator("admin")
    rid = "resident_333333333333"
    policy.grant("alice", rid, "@actions")
    names = ("DeliverMessage", "UpdateResidentSettings", "UpdateResidentReporting",
             "RestartSession", "CancelInput", "UpdateResident", "ForkResident",
             "ApplyLineageChanges", "DeliverMessage")
    args = {"resident_id": rid, "lineage_id": LINEAGE, "source_resident_id": rid}
    expected = {name: permission_system.allows("alice", name, args) for name in names}
    assert expected["DeliverMessage"] and not expected["ApplyLineageChanges"]
    store = policy.implementation.store
    with patch.object(permission_system, "enforcement_enabled", wraps=permission_system.enforcement_enabled) as switch, \
            patch.object(store, "snapshot", wraps=store.snapshot) as snapshot:
        actual = permission_system.allows_each("alice", iter(names), args)
        assert list(actual.items()) == list(expected.items())
        assert (switch.call_count, snapshot.call_count) == (1, 1)
    policy.deny("alice", rid, "@actions")
    assert not permission_system.allows_each("alice", names, args)["DeliverMessage"]
    mixed = names + ("SetPermissionSystemEnabled", "ActivatePermissionScheme", "GetPermissionSchemeActivationPreview")
    for enabled in (False, True):
        permission_system.set_enforcement("admin", enabled)
        for actor in ("alice", "admin", "portal", ""):
            assert permission_system.allows_each(actor, mixed, args) == {
                name: permission_system.allows(actor, name, args) for name in mixed
            }


def test_permitted_stops_at_requested_batch_and_keeps_duplicates(monkeypatch):
    """列表调用者只取首个答案时，后续候选既不读取也不判定。"""
    policy = enable(monkeypatch)
    policy.users("alice")
    policy.grant("alice", LINEAGE, "@actions")
    ids = [LINEAGE, LINEAGE, "lineage_333333333333", LINEAGE, "lineage_555555555555"]
    seen = []

    def candidates():
        for value in ids:
            seen.append(value)
            yield value

    allowed = permission_system.permitted("alice", "GetLineage", "lineage_id", candidates(), batch=2)
    first = next(allowed)
    assert seen == ids[:2]
    assert [first, *allowed] == list(permission_system.permitted("alice", "GetLineage", "lineage_id", ids))
    assert seen == ids


def test_page_buttons_and_entry_rows_share_reads_without_sharing_grants(monkeypatch):
    from unittest.mock import patch
    from management_portal.web.http_portal_session import PAGE_ARGUMENTS, PAGE_INSTRUCTIONS
    from tests.support.permission_test_support import Fact

    policy = enable(monkeypatch)
    policy.users("alice", "bob", category="intern")
    resources = [f"Demo{i}" for i in range(16)]
    policy.place(*(Fact("project", key, creator="bob") for key in resources))
    for i, key in enumerate(resources):
        policy.grant("alice", key, "@full" if i % 2 else "@read")
    calls = [(name, PAGE_ARGUMENTS.get(name)) for name in PAGE_INSTRUCTIONS]
    calls.extend([("CreatePermissionEntry", {"r": key}) for key in resources])
    expected = [permission_system.allows("alice", name, args) for name, args in calls]
    writes = dict(zip(resources, expected[-len(resources):], strict=True))
    assert set(writes.values()) == {False, True}
    implementation = policy.implementation
    with patch.object(implementation.store, "snapshot", wraps=implementation.store.snapshot) as snapshots, \
            patch.object(implementation.schemes, "require_current_declaration",
                         wraps=implementation.schemes.require_current_declaration) as declarations:
        assert permission_system.button_decisions("alice", calls) == (True, expected)
        assert snapshots.call_count == 1
        assert declarations.call_count == len(PAGE_INSTRUCTIONS) + 1
        snapshots.reset_mock()
        declarations.reset_mock()
        page = permission_system.manage("ListPermissionEntries", {"p": "alice", "limit": 100}, actor="alice")
        assert snapshots.call_count == declarations.call_count == 1
        assert {row["r"]: row["allows"]["UpdatePermissionEntry"]
                for row in page["entries"] if row["r"] in writes} == writes


def test_single_admin_check_reads_only_its_account_and_preview_stays_committed(monkeypatch):
    from management_portal.permission_system import administrators, categories
    from management_portal.permission_system.access import identity_store

    policy = enable(monkeypatch)
    policy.users("alice", "bob", "carol")
    policy.administrator("alice")
    owner = categories.accounts()
    expected = owner.user("alice")
    decoded = []
    decode = identity_store.decode

    def observe(kind, tables):
        if kind == "access":
            decoded.append([row["username"] for row in tables["user_accounts"]])
        return decode(kind, tables)

    monkeypatch.setattr(identity_store, "decode", observe)
    assert owner.user("alice", read_only=True) == expected
    assert not administrators.is_administrator("absent", read_only=True)
    with owner.state.transaction() as connection:
        connection.execute("UPDATE user_accounts SET status='disabled' WHERE username=%s", ("alice",))
        assert not administrators.is_administrator("alice")
        assert administrators.is_administrator("alice", read_only=True)
    assert not administrators.is_administrator("alice", read_only=True)
    assert decoded == [["alice"], [], ["alice"], ["alice"], ["alice"]]


def test_account_list_skips_empty_rows_and_batches_shared_actions(monkeypatch):
    from unittest.mock import patch
    from management_portal.web.views.user_permissions import with_user_allows

    policy = enable(monkeypatch)
    policy.users("alice", "bob", "carol", category="intern")
    policy.grant("alice", "bob", "UpdateUser")
    users = [{"username": user} for user in ("bob", "carol")]
    flags = {name: permission_system.allows("alice", name)
             for name in ("UpdateUserStatus", "UpdateUserCategory")}
    with patch.object(permission_system, "enforcement_enabled", wraps=permission_system.enforcement_enabled) as switch:
        assert with_user_allows("alice", []) == []
        switch.assert_not_called()
        result = with_user_allows("alice", users)
        assert switch.call_count == 2
    assert [row["allows"] for row in result] == [
        {**flags, "UpdateUser": True}, {**flags, "UpdateUser": False},
    ]
