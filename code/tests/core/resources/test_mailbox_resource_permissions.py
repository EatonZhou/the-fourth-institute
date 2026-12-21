"""Todo-only resource entry scope, real PAR and persisted owner records.

:module: resource.service
:design: decision_c54e68a82d7a
"""
import pytest
from management_portal.resources import mailbox_todos as todos; from management_portal import permission_system
from management_portal.resources import isa
from management_portal.resources.runtime import create_local_resource_service
from management_portal.hatg.contracts import InstructionCall, InstructionContext
from tests.support.permission_test_support import permissions, Fact

R = "resident_111111111111"

@pytest.fixture
def scoped(permissions, monkeypatch):
    permissions.users("CASE-A", "CASE-B", category="intern")
    permissions.place(Fact("resident", R))
    service = create_local_resource_service()
    monkeypatch.setattr(isa, "_service", lambda: service)
    kernel = isa.build_kernel()
    def call(actor, name, args, **envelope):
        return kernel.execute(InstructionCall(instruction=name, arguments=args, **envelope),
                              InstructionContext(caller=actor, entry="harness"))
    return service, call


def test_user_scope_cannot_be_replaced_and_revocation_blocks_replay(scoped, permissions):
    service, call = scoped
    shared_write = permissions.holds(R, "@write", "@shared")
    own = todos.create("CASE-A", "own", user_id="CASE-A")
    rid = own["resource_id"]
    permissions.grant(R, rid, "@full")
    args = {"resource_id": rid, "changes": {"completed": True}}
    assert call(R, "UpdateResource", args, expected_version=1).error["code"] == "instruction.forbidden"
    assert call(R, "ReadResource", {"address": rid}).error["code"] == "instruction.not_found"
    permissions.grant(R, "personal_space:CASE-A", "@write")
    opts = {"expected_version": 1, "idempotency_key": "update-owned"}
    first = call(R, "UpdateResource", args, **opts)
    assert first.status == "committed", first.error
    permissions.grant(R, "personal_space:CASE-A", "@write", effect="deny")
    assert call(R, "UpdateResource", args, **opts).error["code"] == "instruction.forbidden"
    assert call(R, "ReadResource", {"address": rid}).error["code"] == "instruction.not_found"
    assert todos.get("CASE-A", rid)["version"] == 2
    assert not permissions.holds(R, "@write", "personal_space:CASE-A")
    assert permissions.holds(R, "@write", "@shared") == shared_write


@pytest.mark.parametrize("instruction,scope", [
    ("RegisterResource", "@directory"), ("RegisterResource", "CASE-A"),
    ("RegisterResource", "personal_space:CASE-A"),
    ("UpdateResource", "CASE-A"), ("UpdateResource", "item"),
    ("ReadResource", "CASE-A"), ("ReadResource", "item"),
])
def test_original_instruction_denies_remain_authoritative(scoped, permissions, instruction, scope):
    service, call = scoped
    item = todos.create("CASE-A", "private", user_id="CASE-A")
    rid = item["resource_id"]
    permissions.grant(R, "personal_space:CASE-A", "@write")
    permissions.grant(R, rid, "@full")
    permissions.grant(R, rid if scope == "item" else scope, instruction, effect="deny")
    args = {"RegisterResource": {"resource_type": "mailbox_todo", "fields": {"user_id": "CASE-A", "text": "blocked"}},
            "UpdateResource": {"resource_id": rid, "changes": {"completed": True}},
            "ReadResource": {"address": rid}}[instruction]
    result = call(R, instruction, args, **({"expected_version": 1} if instruction == "UpdateResource" else {}))
    assert result.status == "failed", result
    assert result.error["details"]["reason"] == "denied"
    assert todos.get("CASE-A", rid) == item
    assert len(todos.search_resources("CASE-A", user_id="CASE-A")["items"]) == 1


def test_authorized_resident_can_order_delete_and_spoofed_scope_is_rejected(scoped, permissions):
    service, call = scoped
    item = todos.create("CASE-A", "private", user_id="CASE-A"); rid = item["resource_id"]
    permissions.grant(R, "personal_space:CASE-A", "@write")
    permissions.grant(R, rid, "@full")
    for name, args in [
        ("UpdateResource", {"user_id": "CASE-A", "resource_id": rid, "changes": {"completed": True}}),
        ("UpdateResource", {"resource_id": rid, "changes": {"user_id": "CASE-B", "completed": True}}),
    ]:
        result = call(R, name, args, **({"expected_version": 1} if name == "UpdateResource" else {}))
        assert result.status == "failed", result
        assert todos.get("CASE-A", rid) == item
    permissions.grant("CASE-B", "personal_space:CASE-A", "@full")
    permissions.grant("CASE-B", rid, "@full")
    assert call("CASE-B", "UpdateResource", {"resource_id": rid, "changes": {"completed": True}}, expected_version=1).error["code"] == "instruction.forbidden"
    assert call(R, "UpdateResource", {"resource_id": rid, "changes": {"order": {"direction": "up"}}}, expected_version=1).status == "committed"
    assert call(R, "UnregisterResource", {"resource_id": rid}).status == "committed"
    with pytest.raises(KeyError):
        todos.get("CASE-A", rid)


@pytest.mark.parametrize("size", [1, 17])
def test_scoped_read_filter_batches_owner_lookup_before_counts(scoped, permissions, monkeypatch, size):
    from management_portal.resources.providers import mailbox_todo

    service, call = scoped
    items = [todos.create("CASE-A", f"private {i}", user_id="CASE-A") for i in range(size)]
    permissions.grant(R, "personal_space:CASE-A", "@write")
    # Deny discovery of one item; the total/count/page must all use that decision.
    permissions.grant(R, items[0]["resource_id"], "ResolveResource", effect="deny")
    calls = []
    read_owners = mailbox_todo.permission_users

    def observe(ids):
        calls.append(list(ids))
        return read_owners(ids)

    monkeypatch.setattr(mailbox_todo, "permission_users", observe)
    result = call(R, "SearchResources", {"resource_type": "mailbox_todo", "user_id": "CASE-A", "limit": 1})
    assert result.status == "committed", result.error
    assert result.result["total"] == size - 1
    assert len(calls) == 1 and len(calls[0]) == size
    assert items[0]["resource_id"] not in str(result.result)
    permissions.grant(R, "personal_space:CASE-A", "@write", effect="deny")
    assert call(R, "SearchResources", {"resource_type": "mailbox_todo", "user_id": "CASE-A"}).status == "failed"


def test_scoped_batch_reads_only_distinct_roots_and_keeps_missing_private(scoped, permissions, monkeypatch):
    from unittest.mock import Mock
    from management_portal.resources.providers import mailbox_todo

    rid = todos.create("CASE-A", "private", user_id="CASE-A")["resource_id"]
    missing = "mailbox_todo_000000000000"
    permissions.grant(R, "personal_space:CASE-A", "@read")
    permissions.grant(R, missing, "@full")
    owners = Mock(wraps=mailbox_todo.permission_users)
    monkeypatch.setattr(mailbox_todo, "permission_users", owners)
    ordinary = {"address": "CASE-A"}
    plain = permission_system.allows(R, "ReadResource", ordinary)
    owners.assert_not_called()
    calls = [ordinary, {"address": rid}, {"address": missing}, {"address": rid + "/nested"}, {"address": rid}]
    assert permission_system.allows_calls(R, "ReadResource", calls) == [plain, True, False, True, True]
    owners.assert_called_once_with([rid, missing])


def test_non_todo_resource_requirements_unchanged(scoped, permissions):
    from management_portal.permission_system.requests import requests
    from management_portal.permission_system import resource_scopes
    service, call = scoped
    permissions.grant(R, "CASE-A", "@full")
    permissions.place(Fact("project", "CASE-P"), Fact("thinking", "thinking_0123456789ab", {"project": "CASE-P"}))
    examples = [("RegisterResource", {"resource_type": "thinking", "fields": {"project_id": "CASE-P"}}),
                ("UpdateResource", {"resource_id": "thinking_0123456789ab", "changes": {"body": "content"}})]
    for name, args in examples:
        old = requests(permissions.scheme, name, args, caller=R)
        build = resource_scopes.bind(name, [args], R, permissions.scheme.source, lambda _: old)
        assert build(args) is old
        assert not permission_system.allows(R, name, args)
    permissions.grant(R, "CASE-P", "@write")
    for name, args in examples:
        assert permission_system.allows(R, name, args)


def test_permission_questions_match_actual_todo_entries(scoped, permissions):
    service, call = scoped
    creation = {"resource_type": "mailbox_todo", "fields": {"user_id": "CASE-A", "text": "question"}}
    assert permission_system.allows(R, "RegisterResource", creation)
    item = todos.create("CASE-A", "own", user_id="CASE-A"); rid = item["resource_id"]
    update = {"resource_id": rid, "changes": {"completed": True}}
    assert not permission_system.allows(R, "UpdateResource", update)
    permissions.grant(R, "CASE-A", "@full")
    assert not permission_system.allows(R, "UpdateResource", update)
    permissions.grant(R, "personal_space:CASE-A", "@write")
    assert permission_system.allows(R, "UpdateResource", update)
    assert permission_system.button_decisions(R, [
        ("UpdateResource", update), ("ReadResource", {"address": rid}),
    ]) == (True, [True, True])
    assert permission_system.allows(R, "ReadResource", {"address": rid})
    assert permission_system.allows(R, "UnregisterResource", {"resource_id": rid})
    assert not permission_system.allows("CASE-B", "UpdateResource", update)
    permissions.grant(R, rid, "UpdateResource", effect="deny")
    assert not permission_system.allows(R, "UpdateResource", update)
    assert call(R, "UpdateResource", update, expected_version=1).error["code"] == "instruction.forbidden"


def test_create_instruction_deny_without_any_generic_permit(scoped, permissions):
    service, call = scoped
    args = {"resource_type": "mailbox_todo", "fields": {"user_id": "CASE-A", "text": "blocked"}}
    assert not permissions.holds(R, "@write", "personal_space:CASE-A")
    assert not permissions.holds(R, "@full", "CASE-A")
    permissions.grant(R, "CASE-A", "RegisterResource", effect="deny")
    assert not permission_system.allows(R, "RegisterResource", args)
    result = call(R, "RegisterResource", args)
    assert result.error["code"] == "instruction.forbidden"
    assert result.error["details"]["reason"] == "denied"
    assert todos.search_resources("CASE-A", user_id="CASE-A")["items"] == []


def test_mixed_batch_preserves_positive_requirements_and_per_item_errors(scoped, permissions, monkeypatch):
    """The ordinary User target and a Todo's veto on that User have different semantics."""
    from unittest.mock import Mock

    ids = [todos.create("CASE-A", str(i), user_id="CASE-A")["resource_id"] for i in range(5)]
    impl = permissions.implementation
    engine = impl.current()[1]
    grants = Mock(wraps=engine.grants)
    monkeypatch.setattr(engine, "grants", grants)
    targets = ["CASE-A", *ids, ids[0]]
    checks = [{"resource_id": rid, "changes": {"completed": True}} for rid in targets]

    def run():
        return permission_system.allows_calls(R, "UpdateResource", checks)

    # A Resident without write access has no ordinary update on the User.
    assert permission_system.allows_calls(R, "UpdateResource", checks[:1]) == [False]
    grants.reset_mock()
    assert not any(run())
    assert grants.call_count == 1
    permissions.grant(R, "CASE-A", "@full")
    assert run() == [True, False, False, False, False, False, False]
    permissions.grant(R, "personal_space:CASE-A", "@write")
    permissions.deny(R, ids[2], "UpdateResource")
    assert run() == [True, True, True, False, True, True, True]
    permissions.deny(R, "CASE-A", "@full")
    assert not any(run())


def test_reference_batch_scopes_items_and_rechecks_after_revoke(scoped, permissions):
    service, _ = scoped
    ids = [todos.create("CASE-A", str(i), user_id="CASE-A")["resource_id"] for i in range(3)]
    foreign = todos.create("CASE-B", "private", user_id="CASE-B")["resource_id"]
    permissions.grant(R, "CASE-A", "@full")
    # Account administration alone does not authorize reading the user's private Todos.
    assert service.references(ids, actor=R)["items"] == [{"status": "denied"}] * len(ids)
    permissions.grant(R, "personal_space:CASE-A", "@read")
    permissions.deny(R, ids[1], "ResolveResource")
    addresses = [*ids, foreign, ids[0], "mailbox_todo_000000000000"]
    items = service.references(addresses, actor=R)["items"]
    assert [item["status"] for item in items] == ["available", "denied", "available", "denied", "available", "missing"]
    assert [item["reference"]["title"] for item in items if "reference" in item] == ["0", "2", "0"]
    assert service.references(addresses, actor="CASE-A")["items"][3] == {"status": "missing"}
    permissions.deny(R, "personal_space:CASE-A", "@read")
    assert service.references(ids, actor=R)["items"] == [{"status": "denied"}] * len(ids)


def test_user_todo_scope_even_without_par_filter(scoped, permissions, monkeypatch):
    monkeypatch.setattr(permission_system, "allows", lambda *args, **kwargs: True)
    with pytest.raises(PermissionError):
        todos.authorize("CASE-B", "CASE-A")
    assert todos.authorize(R, "CASE-A") == "CASE-A"


def test_personal_todo_authorization_is_separate_from_account_admin(scoped, permissions):
    _, call = scoped
    assert permissions.scheme.source["mailbox_todo_scope"] == "personal_space"
    item = todos.create("CASE-A", "private", user_id="CASE-A")
    args = {"address": item["resource_id"]}
    permissions.grant(R, "CASE-A", "@full")
    def check():
        return permission_system.manage("CheckInstructionPermission", {
            "principal_id": R, "instruction": "ReadResource", "arguments": args,
        }, actor="CASE-A")["allowed"]

    assert not check()
    assert not permission_system.allows(R, "ReadResource", args)
    assert call(R, "ReadResource", args).status == "failed"
    permissions.grant(R, "personal_space:CASE-A", "@full")
    assert check()
    assert permission_system.allows(R, "ReadResource", args)
    assert call(R, "ReadResource", args).status == "committed"
    assert not permission_system.allows("CASE-B", "ReadResource", args)


@pytest.mark.parametrize("policy,target", [
    ("legacy", "CASE-A"),
    ("current", "personal_space:CASE-A"),
    ("unmapped", None),
])
def test_todo_owner_policy_across_decision_paths(scoped, permissions, policy, target):
    _, call = scoped
    rid = todos.create("CASE-A", "private", user_id="CASE-A")["resource_id"]
    other = todos.create("CASE-B", "other", user_id="CASE-B")["resource_id"]
    args = {"address": rid}
    # A grant on the item alone never replaces the owner's policy.
    permissions.grant(R, rid, "@full")
    permissions.grant(R, "CASE-A", "@full")
    if policy != "current":
        scheme = permissions.scheme
        rules = dict(scheme.source)
        rules.pop("mailbox_todo_scope")
        if policy == "unmapped":
            rules.pop("mailbox_todo_actions")
        permissions.implementation.schemes.update(scheme.scheme_id, rules, expected_version=1, actor="portal")

    def inspect():
        return permission_system.manage("CheckInstructionPermission", {
            "principal_id": R, "instruction": "ReadResource", "arguments": args,
        }, actor="CASE-A")

    def verify(expected):
        assert permission_system.allows(R, "ReadResource", args) is expected
        batch = [args, {"address": other}, {"address": "mailbox_todo_000000000000"}, args]
        # Legacy User scopes inherit directory reads on the other account.
        assert permission_system.allows_calls(R, "ReadResource", batch) == [expected, policy == "legacy", False, expected]
        assert permission_system.button_decisions(R, [("ReadResource", args)]) == (True, [expected])
        result = call(R, "ReadResource", args)
        assert (result.status == "committed") is expected
        if target is None:
            with pytest.raises(PermissionError, match="未声明待办操作"):
                inspect()
        else:
            check = inspect()
            assert check["allowed"] is expected
            assert check["requests"][0]["resource"] == target

    verify(policy == "legacy")
    permissions.grant(R, "personal_space:CASE-A", "@full")
    verify(target is not None)
    if target:
        permissions.deny(R, "CASE-A", "ReadResource")
        verify(False)


def test_saved_owner_only_and_per_call_errors(scoped, permissions):
    _, call = scoped
    rid = todos.create("CASE-A", "private", user_id="CASE-A")["resource_id"]
    permissions.grant(R, "personal_space:CASE-B", "@full")
    permissions.grant(R, rid, "@full")
    # A caller-provided recipient cannot replace the persisted owner, even on
    # internal permission paths that do not run the public schema validator.
    assert not permission_system.allows(R, "UpdateResource", {
        "resource_id": rid, "changes": {"user_id": "CASE-B"}, "user_id": "CASE-B",
    })
    assert not permission_system.allows(R, "ReadResource", {"address": rid + "/nested"})
    permissions.grant("CASE-B", "personal_space:CASE-A", "@full")
    assert call("CASE-B", "ReadResource", {"address": rid}).error["code"] == "instruction.not_found"
    assert call("CASE-B", "UnregisterResource", {"resource_id": rid}).error["code"] == "instruction.forbidden"
    assert permission_system.allows_calls("CASE-B", "RegisterResource", [
        {"resource_type": "mailbox_todo", "fields": fields}
        for fields in (None, {"user_id": "CASE-A"}, {"user_id": "CASE-B"})
    ]) == [False, False, True]
