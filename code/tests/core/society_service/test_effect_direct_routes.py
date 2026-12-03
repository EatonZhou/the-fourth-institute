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


@pytest.mark.parametrize("ports", [("invoke", "invoke"), ("invoke:in_1", "invoke:in_2"), ("invoke", "invoke:in_2")])
def test_direct_selector_settles_missing_input_to_reducer_once(runtime_store, ports):
    result = run_graph([
        effect("effect_selector", 'output left="one"'),
        effect("effect_reducer", 'output received="${arguments.packets}"'),
    ], [route(key, "effect_selector", "effect_reducer", "output:" + key,
              all_arrived=True, all_arrived_group="pair") | {"target_port": pin} for key, pin in zip(("left", "right"), ports)])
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
    settings = {"description":"保留审核通过的输入", "branches":["pass"], "semantic_prompt":"Review", "program_script":'output pass="accepted"'}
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
    assert decision["control_settings"] == {**settings, "input_count": 2, "output_count": 1}
    assert decision["control_kind"] == "filter"
    assert decision["kind"] == "effect" and decision["id"].startswith("effect_")
    assert after["program"]["wires"][0]["source"] == decision["id"]
    assert after["nodes"][0]["id"] == rid and not after["nodes"][0].get("control_kind")
    assert after["revision"] == before["revision"] + 1 and access[-1] == ("resident", "effect", True, False)

    # Editing the script creates a review candidate while the accepted version stays runnable.
    configure(lid, decision["id"], "effect", {**settings, "program_script":'output pass="candidate"'},
              ACTOR, after["revision"], authorize=lambda *args: None)
    current = aggregate.read_lineage(lid, actor=ACTOR)
    config = next(n["config"] for n in current["program"]["components"] if n["id"] == decision["id"])
    assert config["script"] == settings["program_script"]
    assert config["script_draft"]["description"] == settings["description"]
    assert config["script_draft"]["script"] == 'output pass="candidate"'


def test_delayed_resident_and_rule_join_once_per_manual_trigger(runtime_store, monkeypatch):
    """同一触发的规则和普通 Resident 回复汇合，逆序完成的两轮保持隔离。"""
    resident = "resident_aaaaaaaaaaaa"
    start = "event_source_start"
    group = {"all_arrived": True, "all_arrived_group": "pair"}
    graph = support.create_lineage_with_resident_members({
        "title": "Async reply join", "nodes": [{"id": resident}],
        "program": {"components": [
            {"id": start, "kind": "event_source", "config": {"event_type": "manual.triggered"}},
            effect("effect_rule", 'output rule="${event.payload.prompt}"'),
            effect("effect_join", 'output merged="${arguments.packets}"'),
        ], "wires": [
            route("invoke", start, resident),
            route("rule", start, "effect_rule"),
            route("rule_join", "effect_rule", "effect_join", **group),
            route("reply_join", resident, "effect_join", "output:accepted", **group),
        ]},
    }, ACTOR)
    lineage = graph["lineage_id"]
    messages = iter(["job_both", "job_empty"])
    monkeypatch.setattr(support, "NODE_MESSAGE_SENDER",
                        lambda node, prompt, actor: {"message_id": next(messages)})
    replies = {"job_both": '<packet>{"key":"accepted","message":{"text":"both"}}</packet>',
               "job_empty": '<packet>{"key":"other","message":{"text":"empty"}}</packet>'}
    monkeypatch.setattr(support, "RESIDENT_MESSAGE_EVIDENCE_RESOLVER",
                        lambda node, message, actor: {"reply": replies[message]})
    for prompt in ("both", "empty"):
        domain.emit_program_manual_event(lineage, {"event_source_id": start, "prompt": prompt}, ACTOR)

    for prompt in ("empty", "both"):
        message = "job_" + prompt
        completed = support.complete_resident_message(resident, ACTOR, message, lineage_id=lineage)
        dispatch, = completed["agent_results"][0]["packet_results"]
        delivery, = dispatch["deliveries"]
        assert delivery["status"] == "executed", delivery
        packets = delivery["typed_outputs"]["merged"]
        by_key = {p["key"]: p["message"] for p in packets}
        assert by_key["rule"]["data"]["value"] == prompt
        assert len(packets) == (2 if prompt == "both" else 1)
        if prompt == "both":
            assert by_key["accepted"]["text"] == prompt
        replay = domain.handle_resident_message_completion(resident, ACTOR, message, lineage_id=lineage)
        assert not any(item.get("status") == "executed"
                       for result in replay["agent_results"] for output in result["packet_results"]
                       for item in output["deliveries"])


@pytest.mark.parametrize("key,value", [("input_count", 0), ("input_count", True), ("output_count", 17),
                                        ("input_count", 1.5), ("output_count", 2)])
def test_invalid_gate_dimensions(key, value):
    from management_portal.society_service.lineage.control_nodes import control_fields
    with pytest.raises(ValueError):
        control_fields({"control_kind":"filter", "control_settings":{"branches":["pass"], key:value}}, "effect")


@pytest.mark.parametrize("done, rounds", [(True, 1), (False, 6)])
def test_loop_recipe_resident_round_trip(runtime_store, monkeypatch, done, rounds):
    import json
    from management_portal.society_service.templates import builtins
    from management_portal.society_service.templates.structure import _parts
    from management_portal.society_service.templates.registry import ApplyContext
    from management_portal.society_service.lineage.program_runtime import traversal_counts

    template = next(t for t in builtins.definitions() if t["builtin_key"] == "flow_loop")
    target = "resident_aaaaaaaaaaaa"
    executor = "resident_bbbbbbbbbbbb"
    roles = {"target":{"id":target,"title":"Target"}, "executor":{"id":executor,"title":"Executor"}}
    ctx = ApplyContext("", template, {}, {}, ACTOR)
    components, wires, _ = _parts(ctx, roles)
    judge, = components
    start = "event_source_start"
    sink = "effect_exit"
    graph = support.create_lineage_with_resident_members({
        "title":"Circuit", "nodes":list(roles.values()),
        "program":{"components":[*components, effect(sink, 'output final="${packet.key}"'),
            {"kind":"event_source", "id":start, "config":{"event_type":"manual.triggered"}}],
            "wires":[*wires, route("start", start, target),
                     route("exit", judge["id"], sink, "output:done", limit_fallback_for=executor, limit_fallback_max=5)]},
    }, ACTOR)
    lineage = graph["lineage_id"]
    jobs = []
    def send(node, prompt, actor):
        message = "job_" + str(len(jobs))
        jobs.append((node["id"], message))
        return {"message_id":message}
    monkeypatch.setattr(support, "NODE_MESSAGE_SENDER", send)
    def evidence(node, message, actor):
        key = "done" if done and node == executor else "next"
        return {"reply":"<packet>" + json.dumps({"key":key,"message":{"text":"advance"}}) + "</packet>"}
    monkeypatch.setattr(support, "RESIDENT_MESSAGE_EVIDENCE_RESOLVER", evidence)
    domain.emit_program_manual_event(lineage, {"event_source_id":start,"prompt":"start"}, ACTOR)
    receipts = []
    for index in range(2 * rounds):
        identity, message = jobs[index]
        assert identity == (executor if index % 2 else target)
        receipts.append(support.complete_resident_message(identity, ACTOR, message, lineage_id=lineage,
            completed_at=f"2026-10-14T00:00:{index:02d}Z"))
    assert len(jobs) == 2 * rounds
    assert '"final": "done"' in json.dumps(receipts[-1])
    assert traversal_counts(lineage, {executor}).get(executor, 0) == rounds - 1


def test_connected_gate_pin_is_protected_by_versioned_edit(runtime_store):
    from management_portal.society_service.lineage import aggregate
    from management_portal.society_service.lineage.control_edit import configure
    gate = effect("effect_join", 'output result=true')
    gate.update(control_kind="reducer", control_settings={"input_count":3})
    graph = support.create_lineage_with_resident_members({
        "title":"Pin edit", "nodes":[{"id":"resident_aaaaaaaaaaaa"}],
        "program":{"components":[gate], "wires":[route("third", "resident_aaaaaaaaaaaa", gate["id"])
                                                | {"target_port":"invoke:in_3"}]},
    }, ACTOR)
    lineage = graph["lineage_id"]
    snapshot = aggregate.read_lineage(lineage, actor=ACTOR)
    with pytest.raises(ValueError, match="输入引脚"):
        configure(lineage, gate["id"], "effect",
                  {"input_count":2, "semantic_prompt":"汇合", "program_script":"output result=true"},
                  ACTOR, snapshot["revision"], authorize=lambda *args:None)
    current = aggregate.read_lineage(lineage, actor=ACTOR)
    assert current["revision"] == snapshot["revision"]
    assert current["program"]["wires"][0]["target_port"] == "invoke:in_3"
