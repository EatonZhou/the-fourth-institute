"""Shared test fixtures for lineage invocation prompt budget."""

from management_portal.society_service.lineage import graph_edits as lineage_graph_edits, reads as lineage_reads
from tests.support.effect_script_support import effect_config
from tests.support.isa_test_support import ACTOR, ok, publish_test_members, run


WORK_A = "resident_aaaaaaaaaaaa"


def deliver_config(fixed):
    return effect_config("DeliverMessage", {"resident_id": {"from": "endpoint.target"}, "message": {"value": fixed}}, ["target"])


def _create(title, program):
    created = ok("CreateLineage", {"title": title, "project_id": "project_test"}, key=f"create:{title}")
    lineage = lineage_reads.get_lineage(created["lineage_id"], ACTOR)
    publish_test_members({**lineage, "nodes": [{"id": WORK_A, "title": "Worker"}]})
    lineage_graph_edits._apply_lineage_graph_patch(created["lineage_id"], {"patch": {"program": program}}, ACTOR,
                                                   synchronize_external_projections=True)
    return created["lineage_id"]


def _graph():
    return _create("Runtime input budget", {
        "components": [
            {"id": "event_source_input", "kind": "event_source", "config": {"event_type": "manual.triggered"}},
            {"id": "effect_input", "kind": "effect", "config": deliver_config("FIXED")},
        ],
        "wires": [
            {'id': 'wire_input', 'kind': 'route', 'source': 'event_source_input', 'target': 'effect_input', 'config': {'include_envelope': False, 'unavailable_policy': 'queue', 'queue_limit': 5}},
            {"id": "wire_target", "kind": "target", "source": "effect_input", "source_port": "target", "target": WORK_A},
        ],
    })


def trigger(lineage_id, prompt, key=""):
    return run("TriggerEvent", {"lineage_id": lineage_id, "event_source_id": "event_source_input", "prompt": prompt}, key=key)
