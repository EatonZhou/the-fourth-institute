"""Initial Tool selections through the Society configuration owner.

:module: lineage.service
"""
import pytest

from management_portal.resources.providers.tool import install_portal_tools, module_definitions
from management_portal.society_service.resident import catalog as resident_catalog; from management_portal.society_service import templates
from management_portal.society_service.resident.tool_defaults import NOTICE, RESEARCH, CAPABILITIES
from tests.support.isa_test_support import ACTOR, ok
from tests.support.lineage_lifecycle_test_support import lineage, resident, future_creation_store
from tests.support.resident_creation_test_support import _append_conversation_turn


@pytest.fixture
def records(lineage):
    registered = install_portal_tools(module_definitions())
    return {registered[key]["resource_id"]: registered[key] for key in (NOTICE, RESEARCH)}


def store():
    return resident_catalog.get_catalog().state_store


def selections(rid):
    return store().read_resident_execution_settings(rid)["capability_config"]["tools"]


def as_project(lineage):
    with store().database.transaction() as conn:
        conn.execute("INSERT INTO project_lineage_entries(project_id,lineage_id) VALUES(%s,%s)",
                     ("project_test", lineage))


def test_create_family_and_fork(lineage, records):
    board, research = records
    ordinary = resident(lineage, "ordinary")
    assert [(e["ref"], len(e["capabilities"])) for e in selections(ordinary)] == [(board, 10)]
    as_project(lineage)
    project = resident(lineage, "project member")
    expected = selections(project)
    assert [(e["ref"], len(e["capabilities"])) for e in expected] == sorted([(board, 10), (research, 4)])
    recipe = next(r for r in templates.list_templates() if r["builtin_key"] == "family")
    family = templates.apply(lineage, recipe["template_id"], {"kind": "resident", "resident_ids": [project]}, ACTOR)
    for role in ("router", "steward"):
        assert selections(family[role + "_resident_id"]) == expected

    _append_conversation_turn(project, 0)
    partial = [{**selections(ordinary)[0], "capabilities": ["GetPost"]}]
    store().write_resident_execution_settings(project, {"capability_config": {"tools": partial}})
    limited = ok("ForkResident", {"lineage_id": lineage, "source_resident_id": project,
                                 "title": "Limited child", "fork_mode": "full"}, key="limited-tools-child")
    assert selections(limited["resident_id"]) == partial
    store().write_resident_execution_settings(project, {"capability_config": {"tools": []}})
    child = ok("ForkResident", {"lineage_id": lineage, "source_resident_id": project,
                               "title": "Child", "fork_mode": "full"}, key="empty-tools-child")
    assert selections(child["resident_id"]) == []






@pytest.fixture
def _distribution_modules_before_install(request, monkeypatch, installed_test_owner_storage):
    # Select the distribution before the ordinary per-case installer runs.
    # Reconciliation deliberately retains already registered builtin identities.
    if "distribution" not in request.fixturenames:
        yield
        return
    from management_portal.features import registry as portal_features
    from management_portal.hatg import catalog

    def refresh():
        portal_features.contributions.cache_clear()
        catalog.categories.cache_clear()
        catalog._catalog.cache_clear()
        catalog.instruction_catalog.cache_clear()

    selected = request.node.callspec.params["distribution"]
    features = tuple(f for f in portal_features.FEATURES
                     if f.key not in {"notice_board", "projects"} or f.key in selected)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(portal_features, "FEATURES", features)
            refresh()
            yield
    finally:
        refresh()  # FEATURES has been restored before clearing its consumers.


@pytest.fixture
def isolate_portal_databases(_distribution_modules_before_install, isolate_portal_databases):
    # Extend the shared isolation fixture; keep its reset, guards and installer.
    yield isolate_portal_databases


@pytest.fixture(params=[(), ("notice_board",), ("projects",), ("notice_board", "projects")],
                ids=["neither", "notice-only", "projects-only", "both"])
def distribution(request):
    return {key for feature, key in (("notice_board", NOTICE), ("projects", RESEARCH))
            if feature in request.param}


def test_distribution_defaults(distribution, lineage):
    from management_portal.resources.tool_store import get_registry_store
    from management_portal.society_service.resident.tool_defaults import initial_settings

    installed = install_portal_tools(module_definitions())
    assert distribution == installed.keys() & {NOTICE, RESEARCH}
    leader = resident(lineage, "Distribution leader")
    ordinary = store().read_resident_execution_settings(leader).get("capability_config", {}).get("tools", [])
    assert [e["ref"] for e in ordinary] == ([installed[NOTICE]["resource_id"]] if NOTICE in distribution else [])
    as_project(lineage)
    rid = resident(lineage, "Distribution member")
    expected = {installed[k]["resource_id"]: set(CAPABILITIES[k]) for k in distribution}

    def selected():
        settings = store().read_resident_execution_settings(rid)
        return {e["ref"]: set(e["capabilities"]) for e in settings.get("capability_config", {}).get("tools", [])}

    assert selected() == expected
    store().write_resident_execution_settings(rid, {"capability_config": {"tools": []}})
    registry = get_registry_store()
    for key in sorted(distribution):
        with registry.writer("tool") as writer:
            writer.delete("tool", installed[key]["resource_id"])
        with store().database.read() as conn, pytest.raises(KeyError, match=key):
            initial_settings(conn, {"execution_settings": {}, "lineage_id": lineage})
        with registry.writer("tool") as writer:
            writer.put("tool", installed[key]["resource_id"], installed[key])
    assert selected() == {}  # Explicit deselection remains authoritative.
