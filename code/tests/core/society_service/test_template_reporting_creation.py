"""Template reporting is an initial value for both new and fork roles.

:module: workflow.repository
"""
import pytest
from tests.support.lineage_lifecycle_test_support import lineage, future_creation_store, resident, graph
from tests.support.isa_test_support import ACTOR
from management_portal.society_service import templates; from management_portal.society_service.resident import catalog as resident_catalog, runtime_domain as resident_runtime_domain
from management_portal.society_service.templates.registry import ApplyContext, TemplateError
from management_portal.society_service.templates.structure import create_role

LOW = {"initiative": "low", "quality": "low"}
HIGH = {"initiative": "high", "quality": "high"}

@pytest.mark.parametrize("kind", ["new", "fork"])
@pytest.mark.parametrize("chosen", [{}, {"reporting": HIGH}, {"settings": {"reporting": HIGH}}])
def test_role_and_application_reporting_are_persisted_in_one_creation(lineage, kind, chosen):
    roles = {}
    role = {"key": "child", "from": kind, "reporting": LOW, "settings": {"permission_preset": "ask"}}
    if kind == "fork":
        from tests.support.fork_context_test_support import record_session_turn
        rid = resident(lineage, "Source")
        record_session_turn(resident_catalog.get_catalog().get(rid))
        roles["source"] = {"id": rid, "title": "Source"}
        role["fork_of"] = "source"
    ctx = ApplyContext(lineage, {}, {}, {}, ACTOR, "Child", {"child": chosen})
    result = create_role(ctx, role, roles)
    record = resident_catalog.get_catalog().get(result["id"])
    assert record["reporting"] == (HIGH if chosen else LOW)
    assert resident_runtime_domain.read_resident_runtime_settings(record)["permission_preset"] == "ask"
    assert record["backend"] == "codex"

@pytest.mark.parametrize("policy", [{"initiative": "invalid"}, None, {"quality": "invalid"}])
def test_template_reporting_is_validated_when_saved(lineage, policy):
    with pytest.raises(TemplateError):
        templates.create({"kind": "structure", "title": "Bad", "body": {"roles": [
            {"key": "worker", "from": "new", "reporting": policy}]}}, ACTOR)

def test_invalid_application_reporting_rejected_before_any_role_is_created(lineage):
    template = templates.create({"kind": "structure", "title": "Pair", "body": {"roles": [
        {"key": "first", "from": "new"}, {"key": "second", "from": "new"}]}}, ACTOR)
    before = graph(lineage)["nodes"]
    with pytest.raises(TemplateError):
        templates.apply(lineage, template["template_id"], {"kind": "canvas"}, ACTOR,
            resident_settings={"second": {"reporting": {"initiative": "invalid"}}})
    assert graph(lineage)["nodes"] == before

def test_conflicting_top_and_nested_policy_is_not_silently_discarded(lineage):
    with pytest.raises(TemplateError, match="冲突"):
        templates.create({"kind": "structure", "title": "Conflict", "body": {"roles": [
            {"key": "worker", "from": "new", "reporting": LOW, "settings": {"reporting": HIGH}}]}}, ACTOR)

@pytest.mark.parametrize("kind", ["new", "fork"])
def test_apply_template_preserves_application_top_level_reporting(lineage, kind):
    from tests.support.fork_context_test_support import record_session_turn
    source = resident(lineage, "Source")
    if kind == "fork":
        record_session_turn(resident_catalog.get_catalog().get(source))
    role = {"key": "child", "from": kind, "reporting": LOW, "settings": {"permission_preset": "ask"}}
    if kind == "fork":
        role["fork_of"] = "source"
    template = templates.create({"kind": "structure", "title": "Applied", "body": {"roles": [
        {"key": "source", "from": "target"}, role]}}, ACTOR)
    before = {node["id"] for node in graph(lineage)["nodes"]}
    templates.apply(lineage, template["template_id"], {"kind": "selection", "resident_ids": [source]}, ACTOR,
        resident_settings={"child": {"reporting": HIGH}})
    added = {node["id"] for node in graph(lineage)["nodes"]} - before
    assert len(added) == 1
    record = resident_catalog.get_catalog().get(added.pop())
    assert record["reporting"] == HIGH
    assert resident_runtime_domain.read_resident_runtime_settings(record)["permission_preset"] == "ask"
