"""Lineage menu members follow formal Resident work state.

:module: lineage.hatg
:aspects: ui, behavior
"""
from pathlib import Path
import subprocess

import pytest
from tests.support.permission_test_support import Fact, permissions  # noqa: F401
from tests.support.resident_execution_test_support import resident_record  # noqa: F401


def test_lineage_scope_returns_live_residents(resident_record):
    """成员列表与两个操作方向都使用当前 Lineage 的活动 Resident。"""
    from management_portal.web.web_clients import lineage_domain

    scope = resident_record["lineage_id"]
    ids = [resident_record["resident_id"]]
    result = lineage_domain.get_scope_members("CASE-A", scope)
    assert result["member_kind"] == "resident"
    assert [row["id"] for row in result["members"]] == ids
    for mode in ("resource", "holder"):
        preview = lineage_domain.get_scope_members("CASE-A", scope, selected_ids=ids, mode=mode)
        assert preview["target_ids"] == ids


def test_scope_expansion_filters_and_deduplicates_in_bulk(monkeypatch):
    """批量展开先检查团队归属和可见性，交叠节点只投影一次。"""
    from types import SimpleNamespace
    from management_portal import permission_system
    from management_portal.society_service.lineage import reads

    lids = [f"lineage_{i:012x}" for i in range(701)]
    seen = []

    def graphs(ids):
        seen.append(ids)
        return {lid: {"lineage_node_ids": ["common", "hidden", "child-" + lid]} for lid in ids}

    catalog = SimpleNamespace(team_records=lambda ids: [{"lineage_id": lid} for lid in lids],
                              listing_graph_summaries=graphs)
    residents = SimpleNamespace(get_identity_records=lambda ids: [
        {"resident_id": rid, "registration_state": "ready"} for rid in ids])
    monkeypatch.setattr(reads.lineage_aggregate, "lineage_catalog_store", lambda: catalog)
    monkeypatch.setattr(reads.resident_catalog, "get_catalog", lambda: residents)
    monkeypatch.setattr(reads, "resource_port", SimpleNamespace(get=lambda *a, **kw: {"resource_type": "project"}))
    monkeypatch.setattr(reads, "_actor_can_manage_lineages", lambda actor: True)
    monkeypatch.setattr(reads.resident_access, "actor_can_manage_residents", lambda actor: True)
    monkeypatch.setattr(permission_system, "allows", lambda *a: True)
    monkeypatch.setattr(permission_system, "allows_calls", lambda actor, name, args: [
        row.get("lineage_id") != lids[-1] and row.get("resident_id") != "hidden" for row in args])
    visible = reads.get_scope_members("alice", "Team")["members"]
    assert [row["id"] for row in visible] == lids[:-1]
    assert reads.get_scope_members("alice", "Team", selected_ids=[], mode="holder")["target_ids"] == []
    with pytest.raises(ValueError):
        reads.get_scope_members("alice", "Team", selected_ids=lids, mode="holder")
    assert not seen
    result = reads.get_scope_members("alice", "Team", selected_ids=lids[:-1] + [lids[0]], mode="holder")
    assert result["target_ids"] == ["child-" + lid for lid in lids[:-1]] + ["common"]
    assert seen == [lids[:-1]]


def test_scope_commit_rechecks_preview_and_preserves_individual_authorization(permissions, monkeypatch):
    """预览后目标变化拒绝整批，权限不足只拒绝对应表项，删除限于同一组 P、A、R。"""
    from management_portal.hatg import routing
    from management_portal.hatg.contracts import InstructionCall, InstructionContext, InstructionError
    from management_portal.hatg.page_admission import PageAdmission, bind
    from management_portal.web import web_clients
    from types import SimpleNamespace

    lineages = ["lineage_aaaaaaaaaaaa", "lineage_bbbbbbbbbbbb"]
    permissions.users("alice", "bob")
    permissions.place(Fact("project", "Team"), *(Fact("lineage", lid, {"project": "Team"}) for lid in lineages))
    permissions.grant("alice", lineages[0], "@manage")
    permissions.grant("alice", lineages[0], "@read")
    permissions.grant("alice", "bob", "@manage")
    permissions.grant("alice", lineages[1], "@read")
    permissions.grant("bob", lineages[0], "@read")
    current = lineages.copy()

    def expand(actor, scope_id, *, selected_ids, mode):
        assert (actor, scope_id, selected_ids, mode) == ("alice", "Team", lineages, "resource")
        return {"target_ids": current.copy()}

    monkeypatch.setattr(web_clients, "lineage_domain", SimpleNamespace(get_scope_members=expand))
    context = InstructionContext("alice", "web")

    def invoke(name, **args):
        call = InstructionCall(name, args)
        with bind(PageAdmission(call, "alice", "web", "session")):
            return routing.execute_or_raise(call, context)

    selection = dict(scope_id="Team", mode="resource", selected_ids=lineages)
    preview = invoke("GetScopeMembers", **selection)
    batch = dict(**selection, **preview, target="bob", a="@write")
    current.pop()
    with pytest.raises(InstructionError, match="成员已变化"):
        invoke("ApplyScopePermissions", action="grant", **batch)
    assert not permissions.holds("bob", "@write", lineages[0])
    current.append(lineages[1])
    result = invoke("ApplyScopePermissions", action="grant", **batch)
    assert result["done"] == 1 and len(result["failures"]) == 1, result
    assert permissions.holds("bob", "@write", lineages[0])
    assert not permissions.holds("bob", "@write", lineages[1])
    deleted = invoke("ApplyScopePermissions", action="delete", **batch)
    assert deleted == {"done": 2, "failures": []}
    assert not permissions.holds("bob", "@write", lineages[0])
    assert permissions.holds("bob", "@read", lineages[0])
    # Read access to an exact match is insufficient for the actual deletion.
    permissions.grant("bob", lineages[1], "@write")
    denied = invoke("ApplyScopePermissions", action="delete", **batch)
    assert denied["done"] == 1 and lineages[1] in denied["failures"][0]
    assert permissions.holds("bob", "@write", lineages[1])


def test_scope_revoke_reads_exact_entries_in_batches_and_deletes_independently(permissions, monkeypatch):
    """只读获准的组合，跳过空项和临时凭证。并发改动只回滚所属成员，重放不重复撤销。"""
    from types import SimpleNamespace
    from management_portal.hatg import routing
    from management_portal.hatg.contracts import InstructionCall, InstructionContext
    from management_portal.hatg.page_admission import PageAdmission, bind
    from management_portal.permission_system.engine.model import Entry, PERMIT
    from management_portal.permission_system.engine.store import Store, new_entry_id
    from management_portal.web import web_clients

    permissions.users("alice")
    permissions.administrator("alice")
    ids = [f"resident_{i:012x}" for i in range(503)]
    target = "lineage_aaaaaaaaaaaa"
    permissions.place(Fact("project", "Team"), Fact("lineage", target, {"project": "Team"}))
    permissions.grant("alice", target, "@read")
    permissions.grant("alice", target, "@manage")
    permissions.deny("alice", ids[1], "@manage")
    permissions.grant(ids[0], target)
    permissions.deny(ids[0], target, "@write")
    hidden = permissions.grant(ids[1], target)
    changed = permissions.grant(ids[2], target)
    sibling = permissions.deny(ids[2], target, "@write")
    permissions.grant(ids[-1], target)
    loan = Entry(new_entry_id(), PERMIT, ids[0], "@write", target, expires_at=4102444800.0)
    store = permissions.store
    with store.transaction() as connection:
        store.add(connection, [loan])

    batches, writes = [], []
    lookup = Store.persistent_entry_versions
    execute = routing.execute_or_raise

    def read(store, connection, triples):
        batches.append(triples)
        return lookup(store, connection, triples)

    def write(call, context):
        writes.append(call)
        if len(writes) == 1:
            execute({"instruction": "UpdatePermissionEntry",
                     "arguments": {"entry_id": changed.entry_id, "a": "@read"}}, context)
        return execute(call, context)

    monkeypatch.setattr(Store, "persistent_entry_versions", read)
    monkeypatch.setattr(routing, "execute_or_raise", write)
    monkeypatch.setattr(web_clients, "lineage_domain", SimpleNamespace(
        get_scope_members=lambda *args, **kwargs: {"target_ids": ids}))
    call = InstructionCall("ApplyScopePermissions", dict(scope_id=target, mode="holder",
        selected_ids=ids, target_ids=ids, target=target, a="@write", action="delete"),
        idempotency_key="scope-revoke")
    context = InstructionContext("alice", "web")
    with bind(PageAdmission(call, "alice", "web", "session")):
        result = execute(call, context)
        assert execute(call, context) == result
    assert result["done"] == len(ids) - 2, result["failures"][:3]
    assert ids[1] in result["failures"][0]
    assert ids[2] in result["failures"][1] and "表项已被修改" in result["failures"][1]
    assert len(batches) == 2
    assert [p for batch in batches for p, _, _ in batch] == [ids[0], *ids[2:]]
    assert [c["instruction"] for c in writes] == ["DeletePermissionEntry"] * 3
    assert [c["idempotency_key"].split(":")[-1] for c in writes] == ["0", "2", "502"]
    with store.read() as connection:
        rows = store.entries(connection, where="p_node = ANY(%s) AND r_node = %s", parameters=(ids, target))
    assert {row.entry_id for row in rows} == {loan.entry_id, hidden.entry_id, changed.entry_id, sibling.entry_id}


def test_scope_revoke_read_failure_does_not_become_success(permissions, monkeypatch):
    """失败的读取保留逐项拒绝原因，后续批次仍可独立读取。"""
    from management_portal import permission_system
    from management_portal.hatg.contracts import InstructionContext
    from management_portal.permission_system.engine.store import Store
    from management_portal.permission_system.schemes import ENTRY_MAX

    permissions.users("alice", "bob")
    permissions.grant("alice", "bob", "@manage")
    permissions.grant("alice", "@portal", "@read")
    ids = [f"lineage_{i:012x}" for i in range(ENTRY_MAX + 1)]
    permissions.deny("alice", ids[0], "@read")
    entry = permissions.grant("bob", ids[-1])
    lookup = Store.persistent_entry_versions

    def read(store, connection, triples):
        if triples[0][-1] == ids[1]:
            raise RuntimeError("读取失败")
        return lookup(store, connection, triples)

    monkeypatch.setattr(Store, "persistent_entry_versions", read)
    rows = list(permission_system.persistent_entry_versions(
        InstructionContext("alice", "web"), [("bob", "@write", lid) for lid in ids]))
    assert "ListPermissionEntries" in str(rows[0][2])
    assert all(error is not None and error.code == "instruction.failed" for _, _, error in rows[1:-1])
    assert rows[-1][1:] == ({entry.entry_id: entry.version}, None)


def test_scope_members_follow_live_state_without_losing_edits():
    """成员菜单订阅正式工作状态，保留选择和草稿，并释放旧订阅"""
    script = Path(__file__).with_name('javascript') / 'scope_member_states.cjs'
    result = subprocess.run(['node', str(script)], capture_output=True, text=True, timeout=45)
    assert result.returncode == 0, result.stdout + result.stderr
