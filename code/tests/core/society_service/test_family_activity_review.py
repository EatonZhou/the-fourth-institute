"""An installed pre-Role Family keeps authored settings when native review replaces its graph."""
from copy import deepcopy

from management_portal.society_service.family import tasks
from management_portal.society_service.templates.family_reconcile import reconcile_in_body


def test_structure_upgrade_preserves_interval_custom_prompt_and_user_workflows():
    family = {"facade":"facade", "router":"router", "steward":"steward", "members":[],
              "title":"Team", "goal":"", "route_threshold":60, "review_interval_seconds":86400}
    timer = {"id":"timer", "kind":"event_source", "config":{"interval_seconds":12345}}
    workflow = {"id":"manual", "kind":"effect", "config":{"script":"output ok=true"}}
    review = tasks.defaults("notify_periodic_review")
    review["review"]["prompt"] = "Custom ${facts}"
    route = {"id":"notify", "kind":"route", "source":"timer", "target":"manual", "config":{
             "invoke_profiles":{"effect":{"arguments":{"family_tasks":{"value":review}}}}}}
    block = {"id":"block", "family":family, "elements":[
        {"id":"timer","kind":"component","key":"periodic_review"},
        {"id":"notify","kind":"wire","key":"notify_periodic_review"},
        {"id":"manual","kind":"component","key":"workflow:manual"}]}
    body = {"lineage_id":"lineage", "function_blocks":[block],
            "program":{"components":[timer, deepcopy(workflow)],"wires":[route]}}
    reconcile_in_body(body, block, "sample_admin")
    assert family["review_interval_seconds"] == 12345
    assert tasks.configured(body, block)["review"]["prompt"] == "Custom ${facts}"
    assert workflow in body["program"]["components"] and timer not in body["program"]["components"]
    snapshot = deepcopy(body)
    reconcile_in_body(body, block, "sample_admin")
    assert body == snapshot
