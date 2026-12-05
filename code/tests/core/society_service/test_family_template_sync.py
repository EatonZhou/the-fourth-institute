"""Existing Families follow the running Family template (decision_44cf587c1721).

:module: lineage.team
:design: decision_44cf587c1721
"""

from __future__ import annotations

import pytest
from tests.support.family_test_support import create_graph_object
from tests.support.family_familize_test_support import legacy_family  # noqa: F401

from management_portal.society_service.lineage import domain as lineage_domain; from management_portal.society_service.resident import intake_domain as resident_intake_domain
from management_portal.society_service.coordinator import LineageCoordinator
from management_portal.society_service.family.definition import family_elements
from management_portal.society_service.templates import familize
from management_portal.society_service.lineage import aggregate as lineage_aggregate
from tests.support.isa_test_support import ok
from tests.support.lineage_lifecycle_test_support import future_creation_store, graph, lineage, resident


@pytest.fixture
def charters(monkeypatch):
    monkeypatch.setattr(resident_intake_domain, "deliver_resident_message_content", lambda *a, **k: {})


def _relay(lineage_id: str, family_id: str) -> dict:
    view = graph(lineage_id)
    block = next(item for item in view["function_blocks"] if item["id"] == family_id)
    wire_id = next(item["id"] for item in family_elements(view, block) if item.get("key") == "relay")
    return next(item for item in view["program"]["wires"] if item["id"] == wire_id)


def test_a_family_built_by_an_older_template_is_regenerated_once(legacy_family):
    """旧模板生成的 Family 结构按当前模板重新生成一次，报告改了哪些对象的哪些字段，之后不再提交"""
    body, family = legacy_family
    lineage = body["lineage_id"]
    family_id = family["id"]
    relay = _relay(lineage, family_id)
    config_before = {key: value for key, value in relay["config"].items() if key != "parallel"}
    # The Router relay was an ordered wire before the template made it parallel.
    ok('ApplyLineageChanges', {'lineage_id': lineage, 'operations': [{'op': 'update', 'kind': 'wire', 'id': relay['id'], 'changes': {'config': config_before}}]})
    assert not _relay(lineage, family_id)["config"].get("parallel")

    synced = familize.sync_generated_structure(lineage)
    assert synced["status"] == "synced"
    assert synced["family_ids"] == [family_id]
    assert synced["changes"] == {"wires": {relay["id"]: ["config.parallel"]}}
    assert synced["actor"] == lineage_domain._lineage_runtime_actor(lineage_aggregate.read_lineage_state(lineage))
    assert _relay(lineage, family_id)["config"]["parallel"] is True

    revision = lineage_aggregate.read_lineage_state(lineage)["revision"]
    assert familize.sync_generated_structure(lineage)["status"] == "unchanged"
    assert lineage_aggregate.read_lineage_state(lineage)["revision"] == revision


def test_a_plain_function_block_beside_a_family_does_not_make_the_sync_commit(lineage, charters):
    """Family 旁边没有模板的普通 Function Block 不让同步每次都提交

    普通 Function Block 的 template_id 为空：规范化写成 null，存储读回时不带这个字段。两者是同一个值，
    同步比较结构时不算改动，结果为 unchanged，Lineage 版本不变。
    """
    member, other = resident(lineage, "Member"), resident(lineage, "Other")
    ok("Familize", {"lineage_id": lineage, "resident_ids": [member], "title": "Team"})
    ok("Functionalize", {"lineage_id": lineage, "element_ids": [other], "title": "Plain"})
    revision = lineage_aggregate.read_lineage_state(lineage)["revision"]
    assert familize.sync_generated_structure(lineage)["status"] == "unchanged"
    assert lineage_aggregate.read_lineage_state(lineage)["revision"] == revision


def test_a_lineage_without_a_family_is_left_alone(lineage):
    """没有 Family 的 Lineage 不做同步"""
    resident(lineage, "Solo")
    revision = lineage_aggregate.read_lineage_state(lineage)["revision"]
    assert familize.sync_generated_structure(lineage)["status"] == "none"
    assert lineage_aggregate.read_lineage_state(lineage)["revision"] == revision


def test_a_lineage_deleted_during_the_pass_is_not_a_failure(lineage, charters, monkeypatch):
    """同步途中被删除的 Lineage 不算同步失败

    同步先读出全部 Lineage 再逐个处理；其间被删除的 Lineage 直接跳过，报告里不记失败。
    """
    member = resident(lineage, "Member")
    ok("Familize", {"lineage_id": lineage, "resident_ids": [member], "title": "Team"})
    store = lineage_aggregate.lineage_catalog_store()
    listed = store.listing_records()
    assert lineage in {record["lineage_id"] for record in listed}
    ok("DeleteLineage", {"lineage_id": lineage})
    monkeypatch.setattr(store, "listing_records", lambda: listed)
    assert lineage not in familize.sync_all_generated_structure()["failed"]


def test_the_coordinator_syncs_once_when_it_starts():
    """协调器启动时同步一次模板结构并记录结果"""
    calls = []
    coordinator = LineageCoordinator(
        resume_residents=lambda: {}, resume_resident=lambda _: {}, reconcile_all=lambda: {},
        reconcile_lineage=lambda _: {},
        sync_templates=lambda: calls.append(1) or {"synced": [], "unchanged": 2, "failed": {}},
    )
    coordinator._sync_template_structure()
    assert calls == [1]
    assert coordinator.snapshot()["last_template_sync"]["unchanged"] == 2


def test_guide_sync_preserves_edits_and_recognizes_released_defaults(legacy_family):
    from management_portal.society_service.family import tasks
    from hashlib import sha256
    body, family = legacy_family
    for task, definition in tasks.TASKS.items():
        assert sha256(definition[3].encode()).hexdigest() in tasks.DEFAULT_GUIDE_DIGESTS[task]
    route = next(e["id"] for e in tasks.task_elements(body, family) if e.get("key") == "route")
    wire = next(w for w in body["program"]["wires"] if w["id"] == route)
    saved = wire["config"]["invoke_profiles"]["effect"]["arguments"]["family_tasks"]["value"]
    current = tasks.TASKS["recruit"][3]
    saved["recruit"] = {"guide": current.replace("RelayRequest(member_id=承接成员", "RelayMessage(scope_reviewed=true")}
    saved["route"]["guide"] = "custom router"
    custom = tasks.refresh_guides(body, family)
    assert saved["recruit"]["guide"] == current
    assert saved["route"]["guide"] == "custom router" and "route" in custom
