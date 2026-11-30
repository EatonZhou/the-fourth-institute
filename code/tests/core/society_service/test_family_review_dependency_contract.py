"""
:module: platform.core
"""
from copy import deepcopy

from management_portal.society_service.family.definition import bind_review_activity, family_elements




def test_shared_activity_binding_keeps_the_existing_wire_and_checks_the_holder():
    parent = {
        "id": "family",
        "family": {"facade": "facade", "steward": "current"},
        "elements": [{"id": "review", "key": "duty:review"}, {"id": "done", "key": "member_done"}],
    }
    duty = {
        "id": "review",
        "duty": {"holder_id": "former"},
        "elements": [{"id": "activity", "key": "review_activity"}],
    }
    graph = {"lineage_id": "lineage", "function_blocks": [parent, duty], "program": {"wires": []}}
    bind_review_activity(graph, parent)
    assert family_elements(graph, parent) == parent["elements"]
    assert graph["program"]["wires"] == []

    duty["duty"]["holder_id"] = "current"
    bind_review_activity(graph, parent)
    wire, = graph["program"]["wires"]
    assert (wire["source"], wire["target"]) == ("done", "activity")
    assert wire["config"]["invoke_profiles"]["effect"]["arguments"] == {
        'lineage_id': {'value': 'lineage'}, 'review_key': {'value': 'family.family.review'},
        'facade': {'value': 'facade'}, 'steward': {'value': 'current'},
    }
    before = deepcopy(graph)
    bind_review_activity(graph, parent)
    assert graph == before
