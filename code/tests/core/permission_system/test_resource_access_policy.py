"""
:module: resource.service
"""
from __future__ import annotations

from unittest.mock import Mock

import pytest

from management_portal.resources.access import ResourceAccessPolicy
from tests.support.permission_test_support import permissions


LINEAGE_ID = "lineage_111111111111"
RESIDENT_ID = "resident_222222222222"
INFORMATION_ID = "information_333333333333"


def test_list_users_reads_one_account_revision_and_keeps_live_deletions(monkeypatch):
    from management_portal.permission_system.access.portal_access_control import PortalAccessStore

    reader, writer = PortalAccessStore(), PortalAccessStore()
    writer.upsert_user("alice", actor="portal", display_name="Alice")
    writer.upsert_user("removed", actor="portal")
    writer.delete_user("removed", actor="portal")
    names = [f"guest{i:02d}" for i in range(32)] + ["alice", "removed", "guest00"]
    revision = Mock(wraps=reader.state.revision)
    monkeypatch.setattr(reader.state, "revision", revision)
    users = {row["username"]: row for row in reader.list_users(names)}
    assert "removed" not in users
    assert users["alice"]["configured"] and not users["guest00"]["configured"]
    assert revision.call_count == 1
    users["alice"]["display_name"] = "Changed locally"
    assert reader.user("alice")["display_name"] == "Alice"
    writer.upsert_user("alice", actor="portal", status="disabled")
    assert next(row for row in reader.list_users(names) if row["username"] == "alice")["status"] == "disabled"


def test_batch_checks_one_declaration_but_decides_each_target_again(permissions, monkeypatch):
    from management_portal import permission_system

    permissions.users("reader")
    permissions.grant("reader", RESIDENT_ID, "@viewer")
    implementation = permissions.implementation
    check = Mock(wraps=implementation.schemes.require_current_declaration)
    monkeypatch.setattr(implementation.schemes, "require_current_declaration", check)
    arguments = [{"resident_id": RESIDENT_ID}, {"resident_id": LINEAGE_ID}, {}] * 32

    def decisions():
        return permission_system.allows_calls("reader", "GetResident", arguments)

    assert decisions() == [True, False, False] * 32
    assert check.call_count == 1
    check.side_effect = PermissionError("unpublished decision slots")
    assert decisions() == [False] * len(arguments)
    check.side_effect = None
    permissions.deny("reader", RESIDENT_ID, "GetResident")
    assert decisions() == [False] * len(arguments)
    assert check.call_count == 3


def test_batch_resolves_saved_permission_entries_per_call(permissions):
    from management_portal import permission_system

    permissions.users("reader", category="intern")
    managed = permissions.grant("reader", LINEAGE_ID, "@admin")
    other = permissions.grant("reader", RESIDENT_ID, "@viewer")
    arguments = [
        {"entry_ids": [managed.entry_id]},
        {"entry_ids": [other.entry_id]},
        {"entry_ids": [managed.entry_id, other.entry_id]},
        {"entry_ids": ["missing"]},
    ]
    assert permission_system.allows_calls("reader", "DeletePermissionEntry", arguments) == [True, False, False, False]


def test_actor_checks_need_an_active_user_or_a_resident():
    """有效主体检查只接受有效的 User 或 Resident：停用的 User 与 Portal 服务身份被拒绝。"""
    from management_portal.permission_system.access.portal_access_control import get_portal_access_store, is_active_user_or_resident

    assert is_active_user_or_resident("bob")
    assert is_active_user_or_resident(RESIDENT_ID)
    assert not is_active_user_or_resident("portal")
    assert not is_active_user_or_resident("")
    get_portal_access_store().upsert_user("bob", actor="CASE-A", status="disabled")
    assert not is_active_user_or_resident("bob")


def test_disabled_account_keeps_tokens_revoked_after_reactivation(isolated_portal_case):
    """停用账号只撤销该用户的令牌，事务回滚或仅注销会话时保留令牌。"""
    from management_portal.permission_system.access import identity_store
    from management_portal.permission_system.access.portal_access_control import PortalAccessStore, PortalCredentialStore
    from management_portal.permission_system.access.user_enrollment import UserEnrollment, revoke_user_tokens

    identity_store.install()
    access = PortalAccessStore()
    enrollment = UserEnrollment(access, PortalCredentialStore())
    for username, digest in (("first-user", "a" * 64), ("other-user", "b" * 64)):
        access.upsert_user(username, actor="portal", status="active")
        enrollment.create_token(username, digest)

    access.upsert_user("first-user", actor="portal", revoke_sessions=True, revoke_personal_tokens=False)
    assert enrollment.list_tokens("first-user")[0]["status"] == "active"
    with pytest.raises(RuntimeError, match="rollback"):
        with access.state.transaction():
            access.upsert_user("first-user", actor="portal", status="disabled")
            raise RuntimeError("rollback")
    assert enrollment.list_tokens("first-user")[0]["status"] == "active"

    access.upsert_user("first-user", actor="portal", status="disabled")
    access.upsert_user("first-user", actor="portal", status="active")
    assert enrollment.list_tokens("first-user")[0]["status"] == "revoked"
    assert enrollment.list_tokens("other-user")[0]["status"] == "active"
    assert revoke_user_tokens("first-user") == 0


@pytest.mark.parametrize("actor", ["bob", RESIDENT_ID])
def test_users_and_residents_read_when_permission_system_is_off(actor):
    """权限系统关闭时已登录用户与 Resident 可读取普通资源"""
    assert ResourceAccessPolicy().can_read({"resource_id": INFORMATION_ID, "attributes": {}}, actor=actor)


def test_signed_in_accounts_and_residents_read_resources_contracts(subtests, isolated_portal_case):
    """TAU 测试账号和 Resident 可读取资源，匿名调用被拒绝"""
    with subtests.test(contract='test_tau_account_reads_resources'), isolated_portal_case():
        policy = ResourceAccessPolicy()
        private_record = {'resource_id': INFORMATION_ID, 'attributes': {}}
        policy.authorize_read(private_record, actor='test-actor')
        policy.authorize_read(private_record, actor='test-actor-other')
        with pytest.raises(PermissionError):
            policy.authorize_read(private_record, actor='')
    with subtests.test(contract='test_resident_principal_reads_resources'), isolated_portal_case():
        policy = ResourceAccessPolicy()
        private_information = {'resource_id': INFORMATION_ID, 'attributes': {}}
        policy.authorize_read(private_information, actor=RESIDENT_ID)
        policy.authorize_read({'resource_id': LINEAGE_ID, 'attributes': {}}, actor=RESIDENT_ID)


def test_token_operations_do_not_load_other_private_records(isolated_portal_case, monkeypatch):
    import hashlib
    import secrets

    from management_portal.permission_system.access import identity_store
    from management_portal.permission_system.access.portal_access_control import PortalAccessStore, PortalCredentialStore
    from management_portal.permission_system.access.user_enrollment import UserEnrollment

    identity_store.install()
    access = PortalAccessStore()
    enrollment = UserEnrollment(access, PortalCredentialStore())
    access.upsert_user("reader", actor="portal")
    access.upsert_user("other", actor="portal")
    token = "dbu_" + secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode()).hexdigest()
    read = identity_store.read_rows

    def bounded(conn, table, *args, **kwargs):
        assert table not in {"user_invitations", "user_access_tokens"}
        return read(conn, table, *args, **kwargs)

    monkeypatch.setattr(identity_store, "read_rows", bounded)
    credential = enrollment.create_token("reader", digest)
    assert enrollment.authenticate(token) == "reader"
    with pytest.raises(ValueError):
        enrollment.create_token("other", digest)
    with pytest.raises(KeyError):
        enrollment.revoke_token("other", credential["credential_id"])
    assert enrollment.list_tokens("other") == []
    assert "secret_sha256" not in enrollment.list_tokens("reader")[0]
    with pytest.raises(RuntimeError, match="rollback"):
        with access.state.transaction():
            assert identity_store.revoke_user_tokens("reader") == 1
            assert enrollment.authenticate(token) == ""
            raise RuntimeError("rollback")
    assert enrollment.authenticate(token) == "reader"
    revoked = enrollment.revoke_token("reader", credential["credential_id"])
    assert revoked["status"] == "revoked" and "secret_sha256" not in revoked
    assert enrollment.revoke_token("reader", credential["credential_id"]) == revoked
    assert enrollment.authenticate(token) == ""


def test_same_revision_in_reset_store_does_not_reuse_account_or_session(isolated_portal_case):
    from management_portal.permission_system.access.portal_access_control import PortalAccessStore

    reader = PortalAccessStore()
    for status in ("active", "disabled"):
        with isolated_portal_case():
            writer = PortalAccessStore()
            writer.upsert_user("reader", actor="portal", status=status)
            assert reader.user("reader")["status"] == status
            assert (reader.active_session_version("reader") is not None) == (status == "active")
