"""
:module: resident.identity
"""
from __future__ import annotations

import pytest

from management_portal.society_service.lineage import domain as lineage_domain
from management_portal.society_service.lineage import reads as lineage_reads, state as lineage_state
from management_portal.society_service.resident import access as resident_access, protocol as resident_protocol, record_domain as resident_record_domain
from management_portal.society_service.lineage import aggregate as lineage_aggregate
from tests.support.lineage_lifecycle_test_support import future_creation_store, lineage, resident  # noqa: F401
from tests.support.isa_test_support import ok


def test_internal_discovery_methods_are_service_only() -> None:
    """内部发现目录与可见性过滤只允许服务账号调用"""
    with pytest.raises(PermissionError, match="service actor"):
        lineage_reads.list_resident_discovery_catalog("ordinary-user")
    with pytest.raises(PermissionError, match="service actor"):
        lineage_reads.list_removed_discovery_residents("ordinary-user", ["resident_aaaaaaaaaaaa"])
    with pytest.raises(PermissionError, match="service actor"):
        resident_access.filter_visible_resident_ids(
            ["resident_aaaaaaaaaaaa"],
            "ordinary-user",
            "ordinary-user",
        )


def test_internal_read_access_projection_filters_for_the_requested_actor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """服务账号代查可见性时按被查询用户的 Lineage 权限过滤 Resident"""
    class AccessStore:
        @staticmethod
        def is_service_actor(actor: str) -> bool:
            return actor == "portal"

    records = {
        "resident_aaaaaaaaaaaa": {
            "resident_id": "resident_aaaaaaaaaaaa",
            "lineage_id": "lineage_aaaaaaaaaaaa",
            "registration_state": "ready",
        },
        "resident_bbbbbbbbbbbb": {
            "resident_id": "resident_bbbbbbbbbbbb",
            "lineage_id": "lineage_bbbbbbbbbbbb",
            "registration_state": "ready",
        },
    }

    class Catalog:
        @staticmethod
        def get_identity_records(resident_ids: list[str]) -> list[dict[str, str]]:
            return [records[resident_id] for resident_id in resident_ids]

    monkeypatch.setattr(resident_access, "get_portal_access_store", lambda: AccessStore())
    monkeypatch.setattr(
        resident_access.resident_catalog,
        "get_catalog",
        lambda: Catalog(),
    )
    requested_lineages: list[list[str]] = []

    def access_records(actor: str, lineage_ids: list[str]):
        requested_lineages.append(lineage_ids)
        return ([{"lineage_id": "lineage_aaaaaaaaaaaa"}] if actor == "sample_peer" else [])

    monkeypatch.setattr(
        resident_access.resident_lineage_host_port,
        "actor_lineage_access_records",
        access_records,
    )

    result = resident_access.filter_visible_resident_ids(
        list(records), "sample_peer", "portal",
    )

    assert result["resident_ids"] == ["resident_aaaaaaaaaaaa"]
    assert requested_lineages == [[
        "lineage_aaaaaaaaaaaa",
        "lineage_bbbbbbbbbbbb",
    ]]


def test_resident_principal_requires_active_matching_lineage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Resident 身份只在所属 Lineage 中且未删除时被认可"""
    resident_id = "resident_aaaaaaaaaaaa"
    lineage_id = "lineage_aaaaaaaaaaaa"
    record = {"resident_id": resident_id, "lineage_id": lineage_id}

    class Catalog:
        @staticmethod
        def get(requested_id: str):
            if requested_id != resident_id or not record:
                raise KeyError(requested_id)
            return record

    monkeypatch.setattr(resident_access.resident_catalog, "get_catalog", lambda: Catalog())
    monkeypatch.setattr(
        resident_access.resident_lineage_host_port,
        "lineage_access_projection",
        lambda requested_id: {"lineage_id": requested_id},
    )

    assert lineage_state.authorize_lineage_resident_principal(lineage_id, resident_id) == resident_id
    with pytest.raises(PermissionError, match="不属于"):
        lineage_state.authorize_lineage_resident_principal("lineage_bbbbbbbbbbbb", resident_id)
    record.clear()  # Physical removal makes a live catalog lookup miss.
    with pytest.raises(PermissionError, match="不属于"):
        lineage_state.authorize_lineage_resident_principal(lineage_id, resident_id)


def test_internal_discovery_catalog_contains_all_formal_lineage_residents(lineage, monkeypatch):
    """发现目录保留正式归属，跳过未就绪和已删除身份，不逐个组装运行图。"""
    first = resident(lineage, "Leader")
    second = resident(lineage, "Member")
    other = ok("CreateLineage", {"title": "Other", "project_id": "project_test"}, key="other")["lineage_id"]
    third = resident(other, "Other member")
    store = lineage_aggregate.lineage_catalog_store().state_store
    expected = lineage_aggregate.read_lineage_state(lineage)
    node = next(n for n in expected["nodes"] if n["id"] == first)
    with store.database.transaction() as connection:
        connection.execute("INSERT INTO lineage_node_references(lineage_id,node_id) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                           (other, first))
        connection.execute("UPDATE residents SET registration_state='initializing' WHERE resident_id=%s", (second,))
    with monkeypatch.context() as patch:
        patch.setattr(lineage_aggregate, "read_lineage_state", lambda *_: pytest.fail("loaded a graph"))
        result = lineage_reads.list_resident_discovery_catalog("portal")
    assert result["schema"] == "tfi.resident-discovery-catalog"
    rows = result["residents"]
    assert [r["resident_id"] for r in rows if r["resident_id"] in (first, second, third)] == sorted([first, third])
    home = next(r for r in rows if r["resident_id"] == first)
    assert home["lineage_id"] == lineage and home["lineage_title"] == "Team"
    assert home["lineage_revision"] == expected["revision"]
    assert home["lineage_refresh_signature"] == expected["updated_at"]
    for key in ("title", "backend", "status", "created_at", "updated_at"):
        assert home[key] == node[key]
    ok("ApplyLineageChanges", {"lineage_id": other, "operations": [{"op": "delete", "kind": "resident", "id": third}]})
    assert all(r["resident_id"] != third for r in lineage_reads.list_resident_discovery_catalog("portal")["residents"])


@pytest.mark.parametrize(("actor", "require_visible"), [("portal", False), ("ordinary-user", True)])
def test_input_state_reads_follow_the_snapshot_service_actor_rule(monkeypatch, actor, require_visible) -> None:
    """读取输入状态时服务账号免可见性检查，普通用户需要能看到该 Resident"""
    class AccessStore:
        @staticmethod
        def is_service_actor(name: str) -> bool:
            return name == "portal"

    seen = []

    def resolve(resident_id, _actor, *, require_visible):
        seen.append(require_visible)
        return type("Target", (), {"resident_id": resident_id, "record": {"resident_id": resident_id}})()

    class Repository:
        from types import SimpleNamespace
        agent_data = SimpleNamespace(message_groups=lambda *_args: {})
        @staticmethod
        def input_state(resident_id, message_id):
            return {"resident_id": resident_id, "message_id": message_id}

        @staticmethod
        def message(_resident_id, _message_id):
            return None

    monkeypatch.setattr(resident_protocol, "get_portal_access_store", lambda: AccessStore())
    monkeypatch.setattr(resident_protocol.resident_input_scope, "permits", lambda *_args: False)
    monkeypatch.setattr(resident_record_domain, "resolve_resident_admission_target", resolve)
    monkeypatch.setattr(resident_protocol.resident_conversation_stream, "get_repository", lambda: Repository())

    state = resident_protocol.get_resident_input_state("resident_aaaaaaaaaaaa", actor, "msg_1")
    assert state["message_id"] == "msg_1"
    assert seen == [require_visible]
