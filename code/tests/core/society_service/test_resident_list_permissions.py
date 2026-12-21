"""Resident lists keep exact per-target decisions with a bounded number of permission reads.

:module: resident.identity
:aspects: functional, performance
:design: decision_d19b9909a674, decision_2a3ff353165c, decision_2fe6fd5367fb
"""
from unittest.mock import Mock

import pytest

from management_portal.society_service.resident import (
    access, backend, catalog, conversation_stream, directory_domain, protocol,
)
from management_portal.society_service.workflow import workflow_delivery_policy
from tests.support.permission_test_support import Fact, permissions  # noqa: F401 - fixture
from tests.support.personal_ama_delegation_test_support import (
    AMA, CALLER, LINEAGE, OTHER_AMA, lend, world,  # noqa: F401 - fixture
)


def test_resident_lists_check_each_target_in_one_permission_snapshot(monkeypatch, permissions):
    """目录、请求和个人列表按目标授权。拒绝项不能进入消息读取，下一次请求立即采用新规则。"""
    actor = "owner"
    lineage = "lineage_aaaaaaaaaaaa"
    ids = [f"resident_{n:012x}" for n in range(1, 9)]
    permissions.users(actor)
    permissions.place(Fact("lineage", lineage, {"personal_space": "personal_space:owner", "user": actor}),
                      *(Fact("resident", rid, {"lineage": lineage}) for rid in ids))
    rows = [dict(resident_id=rid, title=rid, backend="provider_api", lineage_id=lineage,
                 personal_owner_id=actor, registration_state="ready") for rid in ids]
    directory = Mock()
    directory.get_identity_records.return_value = rows
    directory.search_records.return_value = rows
    directory.context_usage_records.return_value = rows
    directory.forward_records.return_value = rows
    monkeypatch.setattr(catalog, "get_catalog", lambda: directory)
    # A private Resident may be readable independently of its Lineage.
    monkeypatch.setattr(access.resident_lineage_host_port, "actor_lineage_access_records", lambda *_: [])
    monkeypatch.setattr(backend, "session_routes_for_bindings", lambda _: {})
    monkeypatch.setattr(backend, "account_id", lambda *args, **kwargs: "account")
    monkeypatch.setattr(workflow_delivery_policy, "_read", lambda _: [])
    repository = Mock()
    repository.public_messages_many.return_value = {}
    repository.user_message_counts.side_effect = lambda keys: dict.fromkeys(keys, 1)
    monkeypatch.setattr(conversation_stream, "get_repository", lambda: repository)
    monkeypatch.setattr(protocol, "read_resident_state_snapshots", lambda wanted, **_: {
        rid: {"resident_id": rid, "state": {"work_state": "idle"}} for rid in wanted
    })
    store = permissions.implementation.store
    snapshot = Mock(wraps=store.snapshot)
    monkeypatch.setattr(store, "snapshot", snapshot)
    eligibility = Mock(wraps=access.actor_can_manage_residents)
    monkeypatch.setattr(access, "actor_can_manage_residents", eligibility)
    costs = {}

    def measure(name, read, *args, **kwargs):
        snapshot.reset_mock()
        eligibility.reset_mock()
        result = read(*args, **kwargs)
        costs[name] = (eligibility.call_count, snapshot.call_count)
        return result

    def keys(items):
        return [item["resident_id"] for item in items]

    assert measure("counts", directory_domain.get_resident_user_message_counts, ids, actor) == dict.fromkeys(ids, 1)
    assert keys(protocol.search_residents(actor, resident_ids=ids)["residents"]) == ids
    permissions.deny(actor, ids[2], "GetResident")
    expected = ids[:2] + ids[3:]
    assert keys(measure("search", protocol.search_residents, actor, resident_ids=ids)["residents"]) == expected
    assert keys(measure("forward", directory_domain.list_resident_forward_targets,
                        actor, lineage_id=lineage)["targets"]) == expected
    assert list(measure("usage", directory_domain.get_resident_context_pressures, ids, actor)) == expected
    assert measure("requests", protocol.list_resident_requests, ids, actor) == []
    assert repository.public_messages_many.call_args.args[0] == expected
    assert keys(measure("mailbox", directory_domain.list_resident_mailbox_identities, ids, actor)) == expected
    assert keys(measure("states", protocol.get_resident_states, ids, actor)["items"]) == expected
    with pytest.raises(KeyError, match="resident not found"):
        directory_domain.get_resident_user_message_counts(ids, actor)
    repository.user_message_counts.assert_called_once_with(ids)
    print("Resident list (actor checks, permission snapshots)", costs)
    assert all(snapshots == 1 for _, snapshots in costs.values()), costs
    assert all(checks <= 2 for checks, _ in costs.values()), costs


def test_search_honors_exact_private_read_without_manage_or_sibling_access(monkeypatch, world):
    """父级凭证不开放私有成员。精确只读凭证不开放管理，撤销后重新查询不可见。"""
    from management_portal.permission_system import temporary

    rows = [dict(resident_id=rid, lineage_id=LINEAGE, personal_owner_id="owner",
                 registration_state="ready") for rid in (OTHER_AMA, AMA)]
    directory = Mock()
    directory.search_records.return_value = rows
    directory.get_identity_records.return_value = rows
    monkeypatch.setattr(catalog, "get_catalog", lambda: directory)
    monkeypatch.setattr(workflow_delivery_policy, "_read", lambda _: [])
    lend(world, resource=LINEAGE, seconds=120)
    assert protocol.search_residents(CALLER)["residents"] == []
    loan = lend(world, resource=AMA, seconds=120)
    match, = protocol.search_residents(CALLER, limit=1)["residents"]
    assert (match["resident_id"], match["can_send"]) == (AMA, False)
    assert protocol.search_residents(CALLER, can_send=True)["residents"] == []
    monkeypatch.setattr(conversation_stream, "get_repository", lambda: pytest.fail("read-only request scan"))
    assert protocol.list_resident_requests([AMA, OTHER_AMA], CALLER) == []
    temporary.revoke(world.store, loan["credential_id"], actor="owner")
    assert protocol.search_residents(CALLER)["residents"] == []


def test_large_directory_keeps_decisions_aligned_across_batches(monkeypatch):
    """跨批次拒绝连续两项，验证结果顺序、传入的动作和完整目标。"""
    from management_portal import permission_system

    ids = [f"resident_{n:012x}" for n in range(502)]
    rows = [dict(resident_id=rid) for rid in ids]
    batches = []

    def decide(actor, instruction, arguments):
        assert (actor, instruction) == ("owner", "GetResident")
        batches.append(arguments)
        return [item["resident_id"] not in ids[499:501] for item in arguments]

    monkeypatch.setattr(access, "actor_can_manage_residents", lambda actor: actor == "owner")
    monkeypatch.setattr(permission_system, "allows_calls", decide)
    assert access.readable_records(rows, "inactive") == []
    assert not batches
    assert access.readable_records(rows, "owner") == rows[:499] + rows[501:]
    assert batches == [rows[:500], rows[500:]]
