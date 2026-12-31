"""Lineage summary and exact wire reads through ISA with PostgreSQL storage."""

from management_portal.society_service.lineage import reads
from tests.support.family_test_support import create_graph_object
from tests.support.family_familize_test_support import charters  # noqa: F401
from tests.support.isa_test_support import ok, run
from tests.support.lineage_lifecycle_test_support import lineage, resident
from tests.support.resident_creation_test_support import future_creation_store  # noqa: F401
from tests.support.permission_test_support import permissions  # noqa: F401


def test_resident_menu_keeps_direct_family_and_router_without_other_members(lineage, charters):  # noqa: F811 - pytest fixtures
    first = resident(lineage, "Member")
    other = resident(lineage, "Other")
    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [first, other]})
    facade = family["facade_resident_id"]
    full = ok("GetLineage", {"lineage_id": lineage})["lineage"]
    menu = ok("GetLineage", {"lineage_id": lineage, "resident_menu_id": facade})["lineage"]
    block = next(b for b in menu["function_blocks"] if "family" in b)
    expected = next(b["family"] for b in full["function_blocks"] if b["id"] == block["id"])
    assert block["family"]["router"] == expected["router"]
    assert block["family"]["resource_id"] == expected["resource_id"]
    assert {n["id"] for n in menu["nodes"]} == {facade, expected["router"]}
    member = ok("GetLineage", {"lineage_id": lineage, "resident_menu_id": first})["lineage"]
    assert next(b["family"]["members"] for b in member["function_blocks"] if "family" in b) == [first]
    assert "program" not in member
    assert run("GetLineage", {"lineage_id": lineage, "resident_menu_id": "resident_000000000000"}).error


def test_visible_lineage_does_not_grant_private_member_summary_or_menu(lineage):
    public = resident(lineage, "Public")
    private = resident(lineage, "Private")
    db = reads.lineage_aggregate.lineage_catalog_store().state_store.database
    db.write(lambda c: c.execute("UPDATE residents SET personal_owner_id=%s WHERE resident_id=%s",
                                 ("another-owner", private)))
    summary = ok("GetLineage", {"lineage_id": lineage, "node_summary": True, "node_ids": [public, private]})
    assert [row["id"] for row in summary["lineage"]["nodes"]] == [public]
    assert run("GetLineage", {"lineage_id": lineage, "resident_menu_id": private}).error


def test_lineage_demand_read_projects_only_requested_postgres_facts(lineage, monkeypatch):
    first = resident(lineage, "Reader")
    other = resident(lineage, "Other")
    manual = create_graph_object(lineage, "component", {
        "kind": "event_source", "title": "Start", "config": {"event_type": "manual.triggered"},
    })
    first_wire = create_graph_object(lineage, "wire", {
        "kind": "route", "source": manual, "target": first, "label": "selected",
    })
    second_wire = create_graph_object(lineage, "wire", {
        "kind": "route", "source": manual, "target": other,
    })
    before = reads.lineage_aggregate.lineage_catalog_store().state_store
    from contextlib import contextmanager

    executed = []
    snapshot = before.database.snapshot

    @contextmanager
    def observed():
        with snapshot() as connection:
            execute = connection.execute
            def note(statement, params=None):
                executed.append((statement, params))
                return execute(statement, params)
            with monkeypatch.context() as patch:
                patch.setattr(connection, "execute", note)
                yield connection

    # The shard owner can return a fresh port object. Observe the class's
    # snapshot from the same authoritative PostgreSQL connection.
    database_type = type(before.database)
    original_snapshot = database_type.snapshot

    @contextmanager
    def audit(database):
        if database.schema != before.database.schema:
            with original_snapshot(database) as connection:
                yield connection
            return
        with observed() as connection:
            yield connection

    monkeypatch.setattr(database_type, "snapshot", audit)
    summary = ok("GetLineage", {"lineage_id": lineage, "node_summary": True})["lineage"]
    assert set(summary) == {"lineage_id", "revision", "title", "nodes"}
    assert {item["id"]: item["title"] for item in summary["nodes"]} == {first: "Reader", other: "Other"}
    assert any("n.node_type=%s" in sql and args[1] == "resident" for sql, args in executed)
    assert not any("lineage_edges" in sql or "lineage_components" in sql for sql, _ in executed)
    executed.clear()

    single = ok("GetLineage", {"lineage_id": lineage, "node_summary": True, "node_ids": [first, first]})["lineage"]
    assert single == {**summary, "nodes": [{"id": first, "title": "Reader"}]}
    assert sum("FROM lineage_nodes" in sql for sql, _ in executed) == 1
    assert not any("n.control" in sql for sql, _ in executed)
    executed.clear()
    menu = ok("GetLineage", {"lineage_id": lineage, "resident_menu_id": first})["lineage"]
    assert menu["revision"] == summary["revision"]
    assert menu["nodes"] == single["nodes"]
    assert menu["edge_counts"] == {"incoming": 0, "outgoing": 0}  # route is a wire
    assert not any("lineage_components" in sql or "lineage_handoff_items" in sql or
                   "n.control" in sql for sql, _ in executed)
    assert "program" not in menu
    assert run("GetLineage", {"lineage_id": lineage, "node_ids": [first]}).error["code"] == "instruction.invalid_arguments"
    assert run("GetLineage", {"lineage_id": lineage, "resident_menu_id": first,
                              "wire_ids": []}).error["code"] == "instruction.invalid_arguments"
    executed.clear()

    selected = ok("GetLineage", {"lineage_id": lineage, "wire_ids": [first_wire, first_wire]})["lineage"]
    assert selected["revision"] == summary["revision"]
    assert selected["program"]["wires"][0]["label"] == "selected"
    assert [item["id"] for item in selected["program"]["wires"]] == [first_wire]
    query, params = next((sql, args) for sql, args in executed if "FROM lineage_edges" in sql)
    assert "e.edge_id=ANY" in query and params[1] == [first_wire, first_wire]
    assert not any("lineage_components" in sql or "lineage_handoff_items" in sql or
                   "FROM residents" in sql or "project_lineage_entries" in sql for sql, _ in executed)

    arguments = {"lineage_id": lineage}
    assert ok("GetLineage", {**arguments, "wire_ids": []})["lineage"]["program"] == {"wires": []}
    assert ok("GetLineage", {**arguments, "wire_ids": ["wire_000000000000"]})["lineage"]["program"] == {"wires": []}
    assert run("GetLineage", {**arguments, "wire_ids": [], "node_summary": True}).error["code"] == "instruction.invalid_arguments"

    ok("ApplyLineageChanges", {**arguments, "operations": [
        {"op": "delete", "kind": "wire", "id": second_wire},
    ]})
    stale = run("ApplyLineageChanges", {**arguments, "operations": [
        {"op": "update", "kind": "wire", "id": first_wire, "changes": {"label": "stale"}},
    ]}, version=selected["revision"])
    assert stale.error["code"] in {"instruction.conflict", "instruction.version_conflict"}
    latest = ok("GetLineage", {**arguments, "wire_ids": [first_wire, second_wire]})["lineage"]
    assert latest["revision"] > selected["revision"]
    assert [item["id"] for item in latest["program"]["wires"]] == [first_wire]


def test_lineage_demand_read_missing_and_denied(lineage, permissions):
    from tests.support.permission_test_support import Fact

    permissions.users("outsider", category="intern")
    permissions.place(Fact("lineage", lineage))
    permissions.deny("outsider", lineage, "@read")
    for selector in ({"node_summary": True}, {"wire_ids": []}):
        result = run("GetLineage", {"lineage_id": lineage, **selector}, actor="outsider")
        assert result.status == "failed" and result.result is None
        missing = run("GetLineage", {"lineage_id": "lineage_000000000000", **selector})
        assert missing.error["code"] == "instruction.not_found"


def test_lineage_demand_empty_summary_and_owned_blackboard_wire(lineage):
    assert ok("GetLineage", {"lineage_id": lineage, "node_summary": True})["lineage"]["nodes"] == []
    member = resident(lineage, "Writer")
    created = ok("ApplyLineageChanges", {"lineage_id": lineage, "operations": [
        {"op": "create", "kind": "component", "ref": "board", "value": {
            "kind": "blackboard", "title": "Notes", "config": {"retention": {}}}},
        {"op": "create", "kind": "wire", "value": {
            "kind": "attach", "source": member, "target": "$ref:board", "config": {"access": "read"}}},
    ]})
    board, wire = created["created_ids"]
    result = ok("GetLineage", {"lineage_id": lineage, "wire_ids": [wire]})["lineage"]
    assert result["program"] == {"wires": [
        {"id": wire, "kind": "attach", "source": member, "source_port": "attach",
         "target": board, "config": {"access": "read"}},
    ]}
