"""Real Effect routes share the packet and trigger-path runtime used by Residents."""
import pytest

from management_portal.society_service.lineage import domain
from tests.support import society_service_test_support as support
from tests.support.lineage_program_runtime_integration_test_support import ACTOR, runtime_store


def effect(name, script):
    return {"id": name, "kind": "effect", "config": {"script": script, "endpoints": []}}


def route(key, source, target, port="output", **config):
    return {"id": "wire_" + key, "kind": "route", "source": source,
            "target": target, "source_port": port, "config": config}


def run_graph(components, wires):
    start = {"id": "event_source_start", "kind": "event_source", "config": {"event_type": "manual.triggered"}}
    graph = support.create_lineage_with_resident_members({
        "title": "Effect route fixture", "nodes": [{"id": "resident_aaaaaaaaaaaa"}],
        "program": {"components": [start, *components], "wires": [
            route("start", start["id"], components[0]["id"]), *wires]},
    }, ACTOR)
    event = domain.lineage_primitives.make_event("manual.triggered", correlation="direct", payload={"prompt": "start"})
    result = domain.dispatch_lineage_program_event(graph["lineage_id"], start["id"], event, ACTOR, cursor="manual:direct")
    return result["results"][0]


@pytest.mark.parametrize("port,expected", [("output", ["yes", "no"]), ("output:pass", ["yes"]), ("output:unknown", [])])
def test_direct_effect_dispatches_only_selected_script_outputs(runtime_store, port, expected):
    result = run_graph([
        effect("effect_filter", 'output pass="yes" reject="no"'),
        effect("effect_sink", 'output seen="${packet.message.data.value}"'),
    ], [route("sink", "effect_filter", "effect_sink", port)])
    assert result["status"] == "executed", result.get("error")
    assert result["outcome_event"]["payload"]["outputs"] == {"pass": "yes", "reject": "no"}
    deliveries = result["packet_dispatch"]["deliveries"]
    assert [item["typed_outputs"]["seen"] for item in deliveries] == expected


def test_direct_selector_settles_missing_input_to_reducer_once(runtime_store):
    result = run_graph([
        effect("effect_selector", 'output left="one"'),
        effect("effect_reducer", 'output received="${arguments.packets}"'),
    ], [route(key, "effect_selector", "effect_reducer", "output:" + key,
              all_arrived=True, all_arrived_group="pair") for key in ("left", "right")])
    deliveries = result["packet_dispatch"]["deliveries"]
    joined = [item for item in deliveries if item["status"] == "executed"]
    assert len(joined) == 1
    assert [packet["key"] for packet in joined[0]["invocation"]["arguments"]["packets"]] == ["left"]


@pytest.mark.parametrize("script,repeats", [('output continue="again"', 5), ('output done="early"', 0)])
def test_bounded_effect_loop_natural_and_capped_exit(runtime_store, script, repeats):
    result = run_graph([
        effect("effect_loop", script), effect("effect_back", 'output next="again"'),
        effect("effect_done", 'output arrived="${packet.key}"'),
    ], [route("again", "effect_loop", "effect_back", "output:continue", traversal_group="rounds", max_traversals=5),
        route("back", "effect_back", "effect_loop"),
        route("exit", "effect_loop", "effect_done", "output:done", limit_fallback_for="rounds", limit_fallback_max=5)])
    dispatch = result["packet_dispatch"]
    stages = [dispatch, *dispatch.get("followups", [])]
    assert len(stages) == 2 * repeats + 1
    deliveries = stages[-1]["deliveries"]
    assert [receipt["typed_outputs"] for receipt in deliveries if receipt["status"] == "executed"] == [{"arrived": "done"}]


def test_silent_effect_joins_as_empty_and_watcher_can_still_run(runtime_store):
    result = run_graph([
        effect("effect_filter", 'if [ "left" = "right" ]; then\n output pass=true\nfi'),
        effect("effect_reduce", 'output unexpected=true'),
    ], [route("silent", "effect_filter", "effect_reduce", "output:pass", all_arrived=True)])
    assert result["outcome_event"]["type"] == "effect.succeeded"
    assert result["packet_dispatch"]["packet_count"] == 0
    assert result["packet_dispatch"]["deliveries"][0]["reason"] == "empty_packet_group"


def test_control_node_storage_switch_conflict_and_atomic_route_rewrite(runtime_store):
    from management_portal.hatg.contracts import InstructionError
    from management_portal.society_service.lineage import aggregate
    from management_portal.society_service.lineage.control_edit import configure
    rid = "resident_aaaaaaaaaaaa"
    settings = {"branches":["pass"], "semantic_prompt":"Review", "program_script":'output pass="accepted"'}
    graph = support.create_lineage_with_resident_members({
        "title":"Flow switch", "nodes":[{"id":rid, "control_kind":"filter", "control_settings":settings}],
        "program":{"components":[effect("effect_sink", "output ok=true")],
                   "wires":[route("pass", rid, "effect_sink", "output:pass")]}}, ACTOR)
    lid = graph["lineage_id"]
    access = []
    def apply(version, **overrides):
        return configure(lid, rid, "effect", {**settings, **overrides}, ACTOR, version,
                         authorize=lambda *args:access.append(args))
    before = aggregate.read_lineage(lid, actor=ACTOR)
    assert before["nodes"][0]["control_kind"] == "filter"
    with pytest.raises(InstructionError):
        apply(before["revision"] - 1)
    with pytest.raises(ValueError, match="出口"):
        apply(before["revision"], branches=["other"])
    result = apply(before["revision"])
    after = aggregate.read_lineage(lid, actor=ACTOR)
    decision = next(node for node in after["program"]["components"] if node["id"] == result["node_id"])
    assert decision["control_settings"] == settings and decision["control_kind"] == "filter"
    assert decision["kind"] == "effect" and decision["id"].startswith("effect_")
    assert after["program"]["wires"][0]["source"] == decision["id"]
    assert after["nodes"][0]["id"] == rid and not after["nodes"][0].get("control_kind")
    assert after["revision"] == before["revision"] + 1 and access[-1] == ("resident", "effect", True, False)
