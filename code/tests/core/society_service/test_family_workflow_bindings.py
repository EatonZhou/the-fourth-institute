"""Family boundaries preserve formal workflows and their durable migration binding.

:module: platform.core
"""

from tests.support.family_familize_test_support import charters  # noqa: F401 - fixture dependencies


from tests.support.family_workflow_bindings_test_support import NAME, flow_objects, install, target_of, workflows
import pytest
from tests.support.family_test_support import create_graph_object

from management_portal.society_service.family.definition import family_elements
from management_portal.society_service.workflow.workflow_bindings_store import WorkflowBindingConflict
from tests.support.isa_test_support import ok
from tests.support.lineage_lifecycle_test_support import future_creation_store, graph, lineage, resident












def move_flow(source, target, member, state):
    result = ok("MoveLineageObjects", {
        "lineage_id": source, "target_lineage_id": target,
        "object_ids": [member, state["steps"]["event"], state["steps"]["effect"]],
    })
    assert result["detached"] == []
    assert member not in {n["id"] for n in graph(source)["nodes"]}
    assert member in {n["id"] for n in graph(target)["nodes"]}


def new_target():
    return ok("CreateLineage", {"project_id": "project_test", "title": "Migrated team"})["lineage_id"]


def test_lineage_family_creation_preserves_workflow_and_direct_route(lineage, workflows):
    """整范围 Family 保留内部工作流与直接成员路由"""
    bindings, calls = workflows
    member = resident(lineage, "Module")
    binding = install(bindings, lineage, member)
    state = bindings.store.get(lineage, member, NAME)
    direct = create_graph_object(lineage, 'wire', {'kind': 'route', 'source': state['steps']['event'], 'target': member})
    before = flow_objects(graph(lineage), state)
    family = ok("Familize", {"lineage_id": lineage, "scope": "lineage"})
    current = graph(lineage)
    assert family["rewired_wire_ids"] == []
    assert member in family["member_resident_ids"]
    assert flow_objects(current, state) == before
    assert target_of(current, direct) == member
    calls.clear()
    assert install(bindings, lineage, member) == binding
    assert calls == ["GetLineage"]
    assert bindings.store.get(lineage, member, NAME) == state


@pytest.mark.parametrize("follow_directly", [False, True], ids=["install", "follow-store"])
@pytest.mark.parametrize("existing_family", [False, True], ids=["family-after-move", "join-family"])
def test_moved_workflow_joins_lineage_family_and_only_rebinds_cache(
    lineage, workflows, follow_directly, existing_family,
):
    """迁移工作流加入 Family 后只更新绑定归属"""
    bindings, calls = workflows
    member = resident(lineage, "Moved module")
    binding = install(bindings, lineage, member)
    state = bindings.store.get(lineage, member, NAME)
    direct = create_graph_object(lineage, 'wire', {'kind': 'route', 'source': state['steps']['event'], 'target': member})
    before = flow_objects(graph(lineage), state)
    target = new_target()
    if existing_family:
        family = ok("Familize", {"lineage_id": target, "scope": "lineage"})
    move_flow(lineage, target, member, state)
    if existing_family:
        ok("UpdateFamily", {"lineage_id": target, "family_id": family["family_id"],
                            "add_member_ids": [member]})
    else:
        family = ok("Familize", {"lineage_id": target, "scope": "lineage"})
    current = graph(target)
    block = next(b for b in current["function_blocks"] if b["id"] == family["function_block_id"])
    assert member in block["family"]["members"]
    assert target_of(current, direct) == member
    assert flow_objects(current, state) == before
    assert not graph(lineage)["program"]["components"]
    assert not graph(lineage)["program"]["wires"]
    assert bindings.store.get(lineage, member, NAME) == state
    calls.clear()
    if follow_directly:
        bindings.store.follow_moved_resident(target, member, NAME, current)
        assert calls == []
    assert install(bindings, target, member) == {**binding, "lineage_id": target}
    assert set(calls) == {"GetLineage"}
    assert bindings.store.get(lineage, member, NAME) is None
    moved = bindings.store.get(target, member, NAME)
    assert moved == {**state, "lineage_id": target, "version": state["version"] + 1}
    assert install(bindings, target, member) == {**binding, "lineage_id": target}
    assert bindings.store.get(target, member, NAME) == moved
    assert graph(target)["revision"] == current["revision"]
    assert flow_objects(graph(target), moved) == before


@pytest.mark.parametrize("moved", [False, True], ids=["same-team", "moved-team"])
@pytest.mark.parametrize("damage", ["missing-target", "changed-target", "missing-invoke", "changed-invoke"])
def test_invalid_workflow_is_refused_without_recreation_or_cache_move(lineage, workflows, moved, damage):
    """工作流缺失或改接时拒绝重建和缓存迁移"""
    bindings, calls = workflows
    member = resident(lineage, "Module")
    install(bindings, lineage, member)
    state = bindings.store.get(lineage, member, NAME)
    target = new_target() if moved else lineage
    if moved:
        move_flow(lineage, target, member, state)
    other = resident(target, "Another module")
    label = damage.split("-")[1]
    wire_id = state["steps"][label]
    if damage.startswith("missing"):
        ok('ApplyLineageChanges', {'lineage_id': target, 'operations': [{'op': 'delete', 'kind': 'wire', 'id': wire_id}]})
    else:
        ok('ApplyLineageChanges', {'lineage_id': target, 'operations': [{'op': 'update', 'kind': 'wire', 'id': wire_id, 'changes': {'target': other}}]})
    before = graph(target)
    calls.clear()
    error = WorkflowBindingConflict if moved else ValueError
    with pytest.raises(error, match="complete workflow|连接"):
        install(bindings, target, member)
    assert set(calls) == {"GetLineage"}
    assert bindings.store.get(lineage, member, NAME) == state
    if moved:
        assert bindings.store.get(target, member, NAME) is None
    assert graph(target)["revision"] == before["revision"]
    assert flow_objects(graph(target), state) == flow_objects(before, state)


def test_local_family_preserves_recursive_internal_source_and_redirects_external_workflow(lineage, workflows):
    """局部 Family 保留嵌套内部路由并重接外部入口"""
    bindings, _calls = workflows
    first, second = resident(lineage, "Inner member"), resident(lineage, "Outer member")
    inner = ok("Familize", {"lineage_id": lineage, "resident_ids": [first]})
    view = graph(lineage)
    inner_block = next(b for b in view["function_blocks"] if b["id"] == inner["function_block_id"])
    owned = {e["id"] for e in family_elements(view, inner_block)}
    internal_event = next(c["id"] for c in view["program"]["components"]
                          if c["id"] in owned and c["kind"] == "event_source")
    route = create_graph_object(lineage, 'wire', {'kind': 'route', 'source': internal_event, 'target': second})
    install(bindings, lineage, second)
    state = bindings.store.get(lineage, second, NAME)
    outsider = resident(lineage, "Shared workflow observer")
    create_graph_object(lineage, 'wire', {'kind': 'route', 'source': state['steps']['event'], 'target': outsider})
    outer = ok("Familize", {"lineage_id": lineage,
                            "resident_ids": [inner["facade_resident_id"], second]})
    view = graph(lineage)
    assert target_of(view, route) == second
    assert target_of(view, state["steps"]["target"]) == outer["facade_resident_id"]
    assert target_of(view, state["steps"]["invoke"]) == state["steps"]["effect"]
    assert state["steps"]["target"] in outer["rewired_wire_ids"]
    assert route not in outer["rewired_wire_ids"]
    third = resident(lineage, "Joining member")
    install(bindings, lineage, third)
    joined = bindings.store.get(lineage, third, NAME)
    create_graph_object(lineage, 'wire', {'kind': 'route', 'source': joined['steps']['event'], 'target': outsider})
    joined_route = create_graph_object(lineage, 'wire', {'kind': 'route', 'source': internal_event, 'target': third})
    ok("UpdateFamily", {"lineage_id": lineage, "family_id": outer["family_id"],
                        "add_member_ids": [third]})
    view = graph(lineage)
    assert target_of(view, joined_route) == third
    assert target_of(view, joined["steps"]["target"]) == outer["facade_resident_id"]


def test_unfamilize_retargets_internal_facade_reference_before_removal(lineage, workflows):
    """解除 Family 前改接保留的门面引用"""
    bindings, _calls = workflows
    member = resident(lineage, "Retained member")
    install(bindings, lineage, member)
    state = bindings.store.get(lineage, member, NAME)
    before = flow_objects(graph(lineage), state)
    family = ok("Familize", {"lineage_id": lineage, "scope": "lineage"})
    facade = family["facade_resident_id"]
    install(bindings, lineage, facade)
    facade_state = bindings.store.get(lineage, facade, NAME)
    direct = create_graph_object(lineage, 'wire', {'kind': 'route', 'source': facade_state['steps']['event'], 'target': facade})
    ok("Unfamilize", {"lineage_id": lineage, "family_id": family["family_id"],
                      "rewire_to_resident_id": member})
    view = graph(lineage)
    assert {n["id"] for n in view["nodes"]} == {member}
    assert flow_objects(view, state) == before
    assert target_of(view, facade_state["steps"]["target"]) == member
    assert target_of(view, direct) == member
    assert not any(w["source"] == facade or w["target"] == facade for w in view["program"]["wires"])
