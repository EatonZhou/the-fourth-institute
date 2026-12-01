"""Family lifecycle through the public ISA and typed element membership.

:module: platform.core
"""
import pytest
from tests.support.family_test_support import create_graph_object
from tests.support.isa_test_support import ok, run
from tests.support.lineage_lifecycle_test_support import future_creation_store, graph, lineage, resident
from tests.support.family_familize_test_support import charters
from management_portal.society_service.family.definition import family_elements


def test_delete_family_removes_nested_contents_but_keeps_outside_objects(lineage, charters):
    """删除 Family 递归清除嵌套内容并保留外部对象

    :module: lineage.hatg"""
    from management_portal.society_service.resident.catalog import get_catalog

    first, second, outside = (resident(lineage, title) for title in ("First", "Second", "Outside"))
    ok("UpdateLineage", {"lineage_id": lineage, "changes": {"leader_resident_id": first}})
    inner = ok("Familize", {"lineage_id": lineage, "resident_ids": [first]})
    outer = ok("Familize", {"lineage_id": lineage, "resident_ids": [inner["facade_resident_id"], second]})
    source = create_graph_object(lineage, "component", {"kind": "event_source",
        "config": {"event_type": "manual.triggered"}})
    owned = create_graph_object(lineage, "component", {"kind": "event_source",
        "config": {"event_type": "manual.triggered"}})
    ok("UpdateFamily", {"lineage_id": lineage, "family_id": inner["family_id"], "add_element_ids": [owned]})
    external_wire = create_graph_object(lineage, "wire", {"kind": "route", "source": source,
        "target": outer["facade_resident_id"]})
    result = ok("DeleteFamily", {"lineage_id": lineage, "family_id": outer["resource_id"]})
    view = graph(lineage)
    expected = {first, second} | {f[key] for f in (inner, outer)
        for key in ("facade_resident_id", "steward_resident_id", "router_resident_id")}
    assert set(result["deleted_resident_ids"]) == expected
    assert all(get_catalog().get_historical(rid)["deleted_at"] for rid in expected)
    assert {n["id"] for n in view["nodes"]} == {outside}
    assert view["leader_resident_id"] == outside
    assert not view["function_blocks"]
    assert {c["id"] for c in view["program"]["components"]} == {source}
    assert not any(w["id"] == external_wire for w in view["program"]["wires"])


@pytest.mark.parametrize("historical", [False, True], ids=["project-leader-rotation", "stored-missing-links"])
def test_delete_nested_roster_with_missing_block_elements(lineage, charters, future_creation_store, monkeypatch, historical):
    """Project leader rotation preserves home ownership; stored incomplete graphs still delete fully."""
    from management_portal.society_service.state_store import get_lineage_data_store
    from management_portal.society_service.resident.catalog import get_catalog
    from management_portal.society_service import principal_hierarchy_domain, resource_client

    monkeypatch.setattr(resource_client, "_query_all", lambda *args, **kwargs: [
        {"resource_id": "project_test", "title": "Project", "attributes": {"path": str(future_creation_store)}}])
    principal = principal_hierarchy_domain.ensure_project("project_test", "sample_admin")
    summary, checklist = (resident(lineage, name) for name in ("Summary", "Checklist"))
    ok("UpdateLineage", {"lineage_id": lineage, "changes": {"leader_resident_id": summary}})
    inner = ok("Familize", {"lineage_id": lineage, "resident_ids": [summary]})
    outer = ok("Familize", {"lineage_id": lineage, "resident_ids": [inner["facade_resident_id"], checklist]})
    outside = resident(lineage, "Outside")
    before = graph(lineage)
    expected = {n["id"] for n in before["nodes"]} - {outside}
    assert len(expected) == 8
    missing = {summary, inner["facade_resident_id"]}
    assert outer["facade_resident_id"] in {n["id"] for n in graph(principal["lineage_id"])["nodes"]}
    if historical:
        with get_lineage_data_store().database.transaction() as connection:
            connection.execute("DELETE FROM function_block_elements WHERE function_block_id=%s AND element_id=ANY(%s)",
                               (inner["function_block_id"], sorted(missing)))
    current = graph(lineage)
    block = next(b for b in current["function_blocks"] if b["id"] == inner["function_block_id"])
    assert block["family"]["members"] == [summary]
    assert block["family"]["facade"] == inner["facade_resident_id"]
    linked = {e["id"] for e in block["elements"]}
    if historical:
        assert missing.isdisjoint(linked)
    else:
        assert missing <= linked
    receipt = ok("DeleteFamily", {"lineage_id": lineage, "family_id": outer["family_id"]})
    assert set(receipt["deleted_resident_ids"]) == expected
    after = graph(lineage)
    assert after["function_blocks"] == []
    assert {n["id"] for n in after["nodes"]} == {outside}
    assert all(get_catalog().get_historical(rid)["deleted_at"] for rid in expected)


def test_delete_nested_family_keeps_parent_and_siblings(lineage, charters):
    """删除嵌套 Family 保留父 Family 与其他成员

    :module: lineage.hatg"""
    first, second = resident(lineage, "First"), resident(lineage, "Second")
    inner = ok("Familize", {"lineage_id": lineage, "resident_ids": [first]})
    inner_blocks = {b["id"] for b in graph(lineage)["function_blocks"]}
    outer = ok("Familize", {"lineage_id": lineage, "resident_ids": [inner["facade_resident_id"], second]})
    outer_blocks = {b["id"] for b in graph(lineage)["function_blocks"]} - inner_blocks
    ok("DeleteFamily", {"lineage_id": lineage, "family_id": inner["family_id"]})
    view = graph(lineage)
    remaining = {b["id"]: b for b in view["function_blocks"]}
    assert set(remaining) == outer_blocks
    assert remaining[outer["function_block_id"]]["family"]["members"] == [second]
    assert {n["id"] for n in view["nodes"]} == {second, *(outer[k] for k in
        ("facade_resident_id", "steward_resident_id", "router_resident_id"))}


def test_delete_family_waits_for_members_and_retries_without_partial_deletion(lineage, charters, monkeypatch):
    """删除 Family 等待成员停止且冲突时不部分删除

    :module: lineage.hatg"""
    from management_portal.society_service.lineage import resident_controls as lineage_resident_controls; from management_portal.society_service.resident import lifecycle_domain as resident_lifecycle_domain
    from management_portal.society_service.templates import familize

    member = resident(lineage, "Busy member")
    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [member]})
    before = graph(lineage)
    busy, stopped = {member}, set()
    monkeypatch.setattr(lineage_resident_controls, "quiesce_lineage_resident", lambda _l, p, _a: stopped.add(p["target"]))
    monkeypatch.setattr(resident_lifecycle_domain, "resident_has_pending_work", lambda rid: rid in busy)
    monkeypatch.setattr(familize, "ROLE_STOP_WAIT_SECONDS", 0)
    result = run("DeleteFamily", {"lineage_id": lineage, "family_id": family["family_id"]})
    assert result.error["code"] == "instruction.conflict" and result.error["retryable"]
    assert graph(lineage)["function_blocks"] == before["function_blocks"]
    assert {n["id"] for n in graph(lineage)["nodes"]} == stopped
    busy.clear()
    ok("DeleteFamily", {"lineage_id": lineage, "family_id": family["family_id"]})
    assert not graph(lineage)["nodes"]


def test_delete_family_aborts_if_contents_change_while_stopping(lineage, charters, monkeypatch):
    """删除 Family 在停止期间内容变化时返回冲突

    :module: lineage.hatg"""
    from management_portal.society_service.lineage import resident_controls as lineage_resident_controls

    first, added = resident(lineage, "First"), resident(lineage, "Added while stopping")
    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [first]})
    changed = []

    def quiesce(*_args):
        if not changed:
            changed.append(True)
            ok("UpdateFamily", {"lineage_id": lineage, "family_id": family["family_id"], "add_member_ids": [added]})
    monkeypatch.setattr(lineage_resident_controls, "quiesce_lineage_resident", quiesce)
    result = run("DeleteFamily", {"lineage_id": lineage, "family_id": family["family_id"]})
    assert result.error["code"] == "instruction.conflict"
    view = graph(lineage)
    block = next(b for b in view["function_blocks"] if b["id"] == family["function_block_id"])
    assert set(block["family"]["members"]) == {first, added}
    assert len(view["nodes"]) == 5


def test_family_changes_roster_and_preserves_nested_block(lineage, charters):
    """Family 成员变更和解散保留嵌套功能块"""
    first, second = resident(lineage, "First"), resident(lineage, "Second")
    inner = ok("Familize", {"lineage_id": lineage, "resident_ids": [first]})
    inner_blocks = graph(lineage)["function_blocks"]
    outer = ok("Familize", {"lineage_id": lineage, "resident_ids": [inner["facade_resident_id"], second]})
    block = next(b for b in graph(lineage)["function_blocks"] if b["id"] == outer["function_block_id"])
    assert {"id": inner["function_block_id"], "kind": "function_block", "key": "member:" + inner["facade_resident_id"]} in block["elements"]
    ok("UpdateFamily", {"lineage_id": lineage, "family_id": outer["family_id"], "remove_member_ids": [second], "route_threshold": 75})
    view = graph(lineage)
    block = next(b for b in view["function_blocks"] if b["id"] == outer["function_block_id"])
    assert block["family"]["members"] == [inner["facade_resident_id"]]
    assert block["family"]["route_threshold"] == 75
    assert second in {n["id"] for n in view["nodes"]}
    assert not any(e.get("key", "").endswith(":" + second) for e in block["elements"])
    ok("Unfamilize", {"lineage_id": lineage, "family_id": outer["family_id"]})
    remaining = graph(lineage)["function_blocks"]
    assert {b['id'] for b in remaining} == {b['id'] for b in inner_blocks}
    assert {b['id']: b['elements'] for b in remaining} == {b['id']: b['elements'] for b in inner_blocks}


def test_tau_fixture_isolation_preserves_existing_family_policy_and_members(lineage, charters):
    """仅移出本次临时成员，完整保留既有 Family 名册、策略和 Resident。"""
    from copy import deepcopy

    kept = resident(lineage, "Existing member")
    fixture = resident(lineage, "Current TAU fixture")
    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [kept, fixture]})
    ok("UpdateFamily", {"lineage_id": lineage, "family_id": family["family_id"],
                        "route_threshold": 73})
    before = graph(lineage)
    original = deepcopy(next(b for b in before["function_blocks"] if b["id"] == family["function_block_id"]))
    ok("UpdateFamily", {"lineage_id": lineage, "family_id": family["family_id"],
                        "remove_member_ids": [fixture]})
    after = graph(lineage)
    remaining = next(b for b in after["function_blocks"] if b["id"] == family["function_block_id"])
    expected = deepcopy(original["family"])
    expected["members"] = [rid for rid in expected["members"] if rid != fixture]
    assert remaining["family"] == expected
    assert remaining["family"]["route_threshold"] == 73
    assert {n["id"] for n in after["nodes"]} == {n["id"] for n in before["nodes"]}
    assert not any(fixture in b.get("family", {}).get("members", []) for b in after["function_blocks"])
    assert ok("GetResident", {"resident_id": fixture})["resident"]["resident_id"] == fixture


def test_tau_creation_records_family_wire_before_fixture_isolation(lineage, charters):
    """Creation and isolation have different original edge sets, from formal ISA."""
    import json
    import subprocess
    from pathlib import Path

    resident(lineage, "Existing member")
    family = ok("Familize", {"lineage_id": lineage, "scope": "lineage"})
    before = graph(lineage)
    fixture = resident(lineage, "New fixture")
    created = graph(lineage)
    block = next(b for b in created["function_blocks"] if b["id"] == family["function_block_id"])
    owned = [e["id"] for e in family_elements(created, block)
             if e["kind"] == "wire" and e["key"].startswith("watch_")
             and e["key"].endswith(f":{fixture}")]
    owned.sort()
    assert fixture in block["family"]["members"]
    assert owned == []
    old_edges = {e["id"] for e in before["program"]["wires"]}
    assert {e["id"] for e in created["program"]["wires"]} == old_edges | set(owned)
    ok("UpdateFamily", {"lineage_id": lineage, "family_id": family["family_id"],
                        "remove_member_ids": [fixture]})
    isolated = graph(lineage)
    assert {e["id"] for e in isolated["program"]["wires"]} == old_edges
    isolated_block = next(b for b in isolated["function_blocks"] if b["id"] == block["id"])
    assert fixture not in isolated_block["family"]["members"]
    # Reconstruct the retired member watch on a copy to check the reader used
    # for historical Lineages, including its missing-wire diagnostic.
    from copy import deepcopy
    legacy = deepcopy(created)
    legacy_block = next(b for b in legacy["function_blocks"] if b["id"] == block["id"])
    source_id = "event_source_000000000099"
    wire_id = "wire_000000000099"
    legacy["program"]["components"].append({"id": source_id, "kind": "event_source",
                                           "config": {"event_type": "resident.work_finished"}})
    legacy["program"]["wires"].append({"id": wire_id, "kind": "watch", "source": source_id,
                                      "source_port": "watch", "target": fixture})
    legacy_block["elements"].extend([{"kind": "component", "key": "member_done", "id": source_id},
                                     {"kind": "wire", "key": "watch_member_done:" + fixture, "id": wire_id}])
    helper = (Path(__file__).parents[3] / 'management_portal/features/test_framework/tau_hatg_view_evidence.js')
    script = """
const assert=require('node:assert/strict'), fs=require('node:fs');
const {residentFamilyManagedWireIds:read}=require(process.argv[1]);
const data=JSON.parse(fs.readFileSync(0,'utf8'));
assert.deepEqual(read(data.created,{residentId:data.fixture}),data.owned);
assert.deepEqual(read(data.isolated,{residentId:data.fixture}),[]);
assert.throws(()=>read(data.created,{residentId:'resident_absent'}),/Complete formal/);
assert.deepEqual(read(data.legacy,{residentId:data.fixture}),[data.wire_id]);
data.legacy.program.wires=data.legacy.program.wires.filter(w=>w.id!==data.wire_id);
assert.throws(()=>read(data.legacy,{residentId:data.fixture}),/missing from formal graph/);
"""
    result = subprocess.run(["node", "-e", script, str(helper)],
        input=json.dumps(dict(created=created, isolated=isolated, fixture=fixture, owned=owned, legacy=legacy, wire_id=wire_id)),
        capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


def test_external_wire_in_another_block_rewires_and_new_member_joins(lineage, charters):
    """Family 重接外部连线并为新成员补齐监听连线"""
    first, second = resident(lineage, "First"), resident(lineage, "Second")
    source = create_graph_object(lineage, "component", {"kind": "event_source", "config": {"event_type": "manual.triggered"}})
    wire = create_graph_object(lineage, "wire", {"kind": "route", "source": source, "target": first})
    other = ok("Functionalize", {"lineage_id": lineage, "element_ids": [source, wire]})
    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [first, second]})
    assert next(w for w in graph(lineage)["program"]["wires"] if w["id"] == wire)["target"] == family["facade_resident_id"]
    added = ok("CreateResident", {"lineage_id": lineage, "family_id": family["family_id"], "title": "New member"})["resident_id"]
    view = graph(lineage)
    block = next(b for b in view["function_blocks"] if b["id"] == family["function_block_id"])
    assert added in block["family"]["members"]
    def member_listeners(resident_id):
        return {e["key"].split(":")[0] for e in family_elements(view, block)
                if e.get("key", "").endswith(":" + resident_id) and e["kind"] == "wire"}
    assert not {"watch_member_queue", "watch_member_done", "watch_member_failed",
                "watch_recovery_finished", "watch_recovery_arrival"} & member_listeners(added)
    assert member_listeners(added) == member_listeners(first)
    from management_portal.society_service.resident.record_domain import resident_owned_workspace_path as _resident_owned_workspace_path
    from management_portal.society_service.resident.record_domain import find_resident as _find_resident
    guide_path = _resident_owned_workspace_path(_find_resident(charters[0][0])) / "family-work-guide.md"
    assert str(guide_path) in charters[0][1]
    guide = guide_path.read_text(encoding="utf-8")
    assert "UpdateFamily" in guide and "UpdateFunctionBlockInstance" not in guide
    ok("Unfamilize", {"lineage_id": lineage, "family_id": family["family_id"], "rewire_to_resident_id": first})
    view = graph(lineage)
    assert next(w for w in view["program"]["wires"] if w["id"] == wire)["target"] == first
    assert any(e["id"] == wire for b in view["function_blocks"] if b["id"] == other["function_block_id"] for e in b["elements"])


def test_familize_template_and_update_keep_generated_identity(lineage, charters):
    """Family 模板更新保留生成元素标识"""
    first, second = resident(lineage, "First"), resident(lineage, "Second")
    template = next(t for t in ok("ListTemplates", {})["templates"] if t.get("builtin_key") == "family")
    applied = ok("ApplyTemplate", {"lineage_id": lineage, "template_id": template["template_id"],
                                   "target": {"kind": "resident", "resident_ids": [first]}})
    family_id = applied["family_id"]
    before_view = graph(lineage)
    assert any(b["id"] == applied["function_block_id"] and b["family"]["resource_id"] == family_id
               for b in before_view["function_blocks"] if "family" in b)
    updated = ok("UpdateFamily", {"lineage_id": lineage, "family_id": family_id,
                                  "add_member_ids": [second], "review_interval_seconds": 600})["function_block"]
    # Role-local keys (such as trigger/invoke) may occur in different duties.
    identities = {(b['id'], e['key']): e['id'] for b in before_view['function_blocks'] for e in b['elements']}
    assert all(e['id'] == identities[(b['id'], e['key'])]
               for b in graph(lineage)['function_blocks'] for e in b['elements']
               if (b['id'], e['key']) in identities)
    assert updated["family"]["review_interval_seconds"] == 600
    count = len(graph(lineage)["nodes"])
    refused = run("UpdateFamily", {"lineage_id": lineage, "family_id": family_id,
                                   "add_member_ids": [applied["facade_resident_id"]]})
    assert refused.error["code"] == "instruction.invalid_arguments"
    assert len(graph(lineage)["nodes"]) == count


def test_familize_template_accepts_mixed_selection(lineage, charters):
    """Family 模板接受成员、嵌套块和组件混合选择"""
    first, second = resident(lineage, "First"), resident(lineage, "Second")
    inner = ok("Familize", {"lineage_id": lineage, "resident_ids": [first]})
    source = create_graph_object(lineage, "component", {"kind": "event_source",
        "config": {"event_type": "manual.triggered"}})
    wire = create_graph_object(lineage, "wire", {"kind": "route", "source": source, "target": second})
    template = next(t for t in ok("ListTemplates", {})["templates"] if t.get("builtin_key") == "family")
    applied = ok("ApplyTemplate", {"lineage_id": lineage, "template_id": template["template_id"],
        "target": {"kind": "selection", "resident_ids": [second],
                   "element_ids": [second, inner["function_block_id"], source, wire]}})
    view = graph(lineage)
    outer = next(b for b in view["function_blocks"] if b["id"] == applied["function_block_id"])
    assert set(outer["family"]["members"]) == {second, inner["facade_resident_id"]}
    elements = {e["id"] for e in outer["elements"]}
    assert inner["function_block_id"] in elements
    assert {source, wire} <= elements
    assert next(w for w in view["program"]["wires"] if w["id"] == wire)["target"] == second


def test_unfamilize_nested_family_restores_outer_leader_successor(lineage, charters):
    """解散嵌套 Family 后外层保留原 leader 继任者"""
    first, second = resident(lineage, "First"), resident(lineage, "Second")
    inner = ok("Familize", {"lineage_id": lineage, "resident_ids": [first]})
    outer = ok("Familize", {"lineage_id": lineage, "resident_ids": [inner["facade_resident_id"], second]})
    ok("Unfamilize", {"lineage_id": lineage, "family_id": inner["family_id"], "rewire_to_resident_id": first})
    remaining = next(b for b in graph(lineage)["function_blocks"] if b["id"] == outer["function_block_id"])
    assert remaining["family"]["members"] == sorted([first, second])
    assert remaining["family"]["previous_leader_id"] == first
    assert any(e["id"] == first and e["kind"] == "resident" for e in remaining["elements"])
    ok("Unfamilize", {"lineage_id": lineage, "family_id": outer["family_id"]})
    assert graph(lineage)["leader_resident_id"] == first


@pytest.mark.parametrize("change", ["member", "workflow", "parent", "entry", "leader"])
def test_unfamilize_rejects_changed_scope_without_partial_unfold(lineage, charters, monkeypatch, change):
    """停止等待期间的公开图更新保留，解除须冲突重试，不能混用新结构与旧名册。"""
    from management_portal.society_service.lineage import resident_controls as lineage_resident_controls

    first, sibling, added = [resident(lineage, title) for title in ("First", "Sibling", "Added")]
    source = create_graph_object(lineage, "component", {"kind": "event_source",
        "config": {"event_type": "manual.triggered"}})
    inner = ok("Familize", {"lineage_id": lineage, "resident_ids": [first]})
    outer = ok("Familize", {"lineage_id": lineage,
        "resident_ids": [inner["facade_resident_id"], sibling]})
    changed = []

    def quiesce(*_args):
        if changed:
            return
        if change in {"member", "parent"}:
            ok("UpdateFamily", {"lineage_id": lineage,
                "family_id": (inner if change == "member" else outer)["family_id"],
                "add_member_ids": [added]})
        elif change == "workflow":
            ok("UpdateFamily", {"lineage_id": lineage, "family_id": inner["family_id"],
                "add_element_ids": [source]})
        elif change == "entry":
            create_graph_object(lineage, "wire", {"kind": "route", "source": source,
                "target": inner["facade_resident_id"]})
        else:
            ok("UpdateLineage", {"lineage_id": lineage, "changes": {"leader_resident_id": added}})
        changed.append(graph(lineage))

    monkeypatch.setattr(lineage_resident_controls, "quiesce_lineage_resident", quiesce)
    arguments = {"lineage_id": lineage, "family_id": inner["family_id"],
                 "rewire_to_resident_id": first}
    result = run("Unfamilize", arguments)
    assert result.error["code"] == "instruction.conflict" and result.error["retryable"] is True
    # The concurrent edit remains authoritative; no roles, parent members,
    # leader or wires were partially removed by the rejected unfold.
    assert graph(lineage) == changed[0]
    ok("Unfamilize", arguments)
    view = graph(lineage)
    parent = next(b for b in view["function_blocks"] if b["id"] == outer["function_block_id"])
    assert set(parent["family"]["members"]) == {first, sibling} | (
        {added} if change in {"member", "parent"} else set())
    assert inner["function_block_id"] not in {b["id"] for b in view["function_blocks"]}
    if change == "workflow":
        assert source in {e["id"] for e in parent["elements"]}
    if change == "leader":
        assert view["leader_resident_id"] == added
    if change == "entry":
        assert next(w for w in view["program"]["wires"] if w["source"] == source)["target"] == first


def test_unfamilize_rejects_role_replacement_at_commit_boundary(lineage, charters, monkeypatch):
    """最终事务内角色身份变更也须拒绝，不能删除等待前的旧角色。"""
    from management_portal.society_service.lineage import graph_edits as lineage_graph_edits

    first, replacement = resident(lineage, "First"), resident(lineage, "Replacement")
    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [first]})
    before = graph(lineage)
    commit = lineage_graph_edits.commit_lineage_edit

    def replace_before_edit(lineage_id, actor, edit, **kwargs):
        def changed(body):
            block = next(b for b in body["function_blocks"] if b["id"] == family["function_block_id"])
            block["family"]["steward"] = replacement
            for element in block["elements"]:
                if element.get("key") == "steward":
                    element["id"] = replacement
            return edit(body)
        return commit(lineage_id, actor, changed, **kwargs)

    monkeypatch.setattr(lineage_graph_edits, "commit_lineage_edit", replace_before_edit)
    result = run("Unfamilize", {"lineage_id": lineage, "family_id": family["family_id"]})
    assert result.error["code"] == "instruction.conflict" and result.error["retryable"] is True
    after = graph(lineage)
    # Stopping closes intake even when a later conflict aborts the structural
    # transaction; retained runtime effects must not be mistaken for deletion.
    for key in ("function_blocks", "program", "leader_resident_id"):
        assert after[key] == before[key]
    assert {n["id"] for n in after["nodes"]} == {n["id"] for n in before["nodes"]}


def test_unfamilize_allows_unrelated_graph_edit_while_stopping(lineage, charters, monkeypatch):
    """冻结解除范围不因无关组件新增而阻止正常解除。"""
    from management_portal.society_service.lineage import resident_controls as lineage_resident_controls

    member = resident(lineage, "Member")
    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [member]})
    added = []

    def quiesce(*_args):
        if not added:
            added.append(create_graph_object(lineage, "component", {"kind": "event_source",
                "config": {"event_type": "manual.triggered"}}))

    monkeypatch.setattr(lineage_resident_controls, "quiesce_lineage_resident", quiesce)
    ok("Unfamilize", {"lineage_id": lineage, "family_id": family["family_id"]})
    view = graph(lineage)
    assert not view["function_blocks"]
    assert {n["id"] for n in view["nodes"]} == {member}
    assert view["leader_resident_id"] == member
    assert added[0] in {c["id"] for c in view["program"]["components"]}
