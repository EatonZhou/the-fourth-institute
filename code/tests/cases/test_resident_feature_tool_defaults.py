"""Initial and cutover Tool selections through the Society configuration owner.

:module: lineage.service
"""
import pytest

from management_portal.resources.providers.tool import ensure_portal_tools
from management_portal.society_service import resident_catalog, templates
from management_portal.society_service.resident_tool_defaults import NOTICE, RESEARCH, CAPABILITIES
from management_portal.society_service.resident_tool_default_migration import migrate
from scripts.migrate_resident_tool_defaults import run
from tests.cases.isa_test_support import ACTOR, ok
from tests.cases.test_isa_lineage_lifecycle import lineage, resident, future_creation_store
from tests.cases.test_resident_folder_creation_contract import _append_conversation_turn


@pytest.fixture
def records(lineage):
    registered = ensure_portal_tools()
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


def test_activation_rollback_and_deselection(lineage, records):
    board, research = records
    before = {"model": "example", "capability_config": {
        "skills": [{"ref": "skill_a", "enabled": True, "required": False}],
        "tools": [{"ref": board, "enabled": False, "required": False, "capabilities": ["GetPost"]}]}}
    rid = resident(lineage, "before activation")
    store().write_resident_execution_settings(rid, before)
    assert run(apply=False)["resident_updates"] == 0
    as_project(lineage)
    assert run(apply=False)["resident_updates"] == 1
    with pytest.raises(RuntimeError, match="rollback"):
        with store().database.transaction() as conn:
            assert migrate(conn, records, apply=True)["resident_updates"] == 1
            raise RuntimeError("rollback")
    assert selections(rid) == before["capability_config"]["tools"]
    assert run(apply=True) == {"previously_applied": False, "resident_updates": 1, "pending_registration": []}
    settings = store().read_resident_execution_settings(rid)
    assert settings["model"] == before["model"]
    assert settings["capability_config"]["skills"] == before["capability_config"]["skills"]
    assert selections(rid) == sorted([*before["capability_config"]["tools"], {
        "ref": research, "enabled": True, "required": False, "capabilities": list(CAPABILITIES[RESEARCH])}], key=lambda entry: entry["ref"])
    store().write_resident_execution_settings(rid, {"capability_config": {"tools": []}})
    assert run(apply=True) == {"previously_applied": True, "resident_updates": 0, "pending_registration": []}
    assert selections(rid) == []


def test_competing_activation_claims(lineage, records):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    rid = resident(lineage, "older resident")
    store().write_resident_execution_settings(rid, {"capability_config": {"tools": []}})
    barrier = Barrier(2)

    def activate():
        barrier.wait(timeout=10)
        return run(apply=True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(activate) for _ in range(2)]
        results = [f.result(timeout=30) for f in futures]
    assert sorted((r["previously_applied"], r["resident_updates"]) for r in results) == [(False, 1), (True, 0)]
    assert [e["ref"] for e in selections(rid)] == [next(iter(records))]


@pytest.fixture(params=[(), ("notice_board",), ("projects",), ("notice_board", "projects")],
                ids=["neither", "notice-only", "projects-only", "both"])
def distribution(request, monkeypatch):
    from management_portal import portal_features
    from management_portal.hatg import catalog

    def refresh():
        portal_features.contributions.cache_clear()
        catalog.categories.cache_clear()
        catalog._catalog.cache_clear()
        catalog.instruction_catalog.cache_clear()

    features = tuple(f for f in portal_features.FEATURES
                     if f.key not in {"notice_board", "projects"} or f.key in request.param)
    monkeypatch.setattr(portal_features, "FEATURES", features)
    refresh()
    yield {key for feature, key in (("notice_board", NOTICE), ("projects", RESEARCH))
           if feature in request.param}
    refresh()


def test_distribution_defaults(distribution, lineage):
    from management_portal.resources.tool_store import get_registry_store
    from management_portal.society_service.resident_tool_defaults import initial_settings

    installed = ensure_portal_tools()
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
        assert run(apply=False)["pending_registration"] == [key]
        with pytest.raises(ValueError, match=key):
            run(apply=True)
        with store().database.read() as conn, pytest.raises(KeyError, match=key):
            initial_settings(conn, {"execution_settings": {}, "lineage_id": lineage})
        with registry.writer("tool") as writer:
            writer.put("tool", installed[key]["resource_id"], installed[key])
    changed = int(bool(expected)) + int(RESEARCH in distribution)
    assert run(apply=False)["resident_updates"] == changed
    assert run(apply=True)["resident_updates"] == changed
    assert selected() == expected
    store().write_resident_execution_settings(rid, {"capability_config": {"tools": []}})
    assert run(apply=True)["previously_applied"]
    assert selected() == {}
