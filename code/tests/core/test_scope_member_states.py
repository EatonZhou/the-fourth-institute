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


def test_scope_members_follow_live_state_without_losing_edits():
    """成员菜单订阅正式工作状态，保留选择和草稿，并释放旧订阅"""
    script = Path(__file__).with_name('javascript') / 'scope_member_states.cjs'
    result = subprocess.run(['node', str(script)], capture_output=True, text=True, timeout=45)
    assert result.returncode == 0, result.stdout + result.stderr
