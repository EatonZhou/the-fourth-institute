"""Function Block canvas reads are definition-only dependency projections."""

from copy import deepcopy

from management_portal.society_service.lineage import reads


def _definition():
    return {
        "lineage_id": "lineage_aaaaaaaaaaaa",
        "revision": 17,
        "principal_hierarchy": {"level": "project"},
        "nodes": [{"id": value, "title": value} for value in (
            "member", "facade", "holder", "endpoint", "unrelated",
        )],
        "function_blocks": [
            {"id": "outer", "elements": [{"id": "target", "kind": "function_block"}],
             "family": {"facade": "facade", "members": ["member"]}},
            {"id": "target", "elements": [
                {"id": "member", "kind": "resident"},
                {"id": "component_a", "kind": "component"},
                {"id": "wire_a", "kind": "wire"},
                {"id": "nested", "kind": "function_block"},
            ], "duty": {"holder_id": "holder"}},
            {"id": "nested", "elements": [{"id": "component_b", "kind": "component"}]},
            {"id": "unrelated_block", "elements": [{"id": "unrelated", "kind": "resident"}]},
        ],
        "program": {
            "components": [
                {"id": "component_a", "kind": "event_source"},
                {"id": "component_b", "kind": "effect"},
                {"id": "component_c", "kind": "observer"},
                {"id": "unrelated_component", "kind": "effect"},
            ],
            "wires": [
                {"id": "wire_a", "source": "component_a", "target": "wire_b"},
                {"id": "wire_b", "source": "component_b", "target": "component_c"},
                {"id": "unrelated_wire", "source": "unrelated_component", "target": "component_c"},
            ],
        },
    }


def test_scoped_get_lineage_reads_one_snapshot_and_skips_runtime_assembly(monkeypatch):
    source = _definition()
    snapshots = []

    def snapshot(lineage_id, actor):
        snapshots.append((lineage_id, actor))
        return deepcopy(source)

    monkeypatch.setattr(reads, "_lineage_snapshot_for_read", snapshot)
    monkeypatch.setattr(reads, "_current_lineage_view_for_read", lambda *_: (_ for _ in ()).throw(AssertionError("runtime view called")))

    result = reads.get_lineage("lineage_aaaaaaaaaaaa", "sample_admin", "target")

    assert snapshots == [("lineage_aaaaaaaaaaaa", "sample_admin")]
    assert set(result) == {"lineage_id", "revision", "function_blocks", "nodes", "program"}
    assert result["revision"] == 17
    assert [item["id"] for item in result["function_blocks"]] == ["target"]
    assert {item["id"] for item in result["nodes"]} == {"member", "holder"}
    assert {item["id"] for item in result["program"]["components"]} == {"component_a", "component_b", "component_c"}
    assert {item["id"] for item in result["program"]["wires"]} == {"wire_a", "wire_b"}


def test_project_visibility_filter_receives_only_block_closure_nodes(monkeypatch):
    source = _definition()
    calls = []
    import management_portal.society_service.principal_hierarchy as hierarchy
    import management_portal.society_service.resident.catalog as resident_catalog

    monkeypatch.setattr(reads, "_lineage_snapshot_for_read", lambda *_: deepcopy(source))
    monkeypatch.setattr(resident_catalog, "get_catalog", lambda: type("Catalog", (), {
        "get_usage_memberships": staticmethod(lambda ids: calls.append(tuple(ids)) or [])
    })())

    def filter_nodes(view, records, can_read):
        calls.append(tuple(node["id"] for node in view["nodes"]))
        assert list(records) == []
        assert isinstance(can_read("sample_admin"), bool)
        for node in view["nodes"]:
            if node["id"] == "member":
                node.clear()
                node.update({"id": "member", "title": "无权访问的 Lineage", "role": {}, "accessible": False})

    monkeypatch.setattr(hierarchy, "project_node_access", filter_nodes)
    result = reads.get_lineage("lineage_aaaaaaaaaaaa", "sample_admin", "target")

    assert calls == [("holder", "member"), ("holder", "member")]
    assert next(node for node in result["nodes"] if node["id"] == "member")["accessible"] is False


def test_missing_block_is_not_found_after_lineage_visibility_check(monkeypatch):
    snapshots = []
    monkeypatch.setattr(reads, "_lineage_snapshot_for_read", lambda lineage_id, actor: snapshots.append((lineage_id, actor)) or _definition())
    try:
        reads.get_lineage("lineage_aaaaaaaaaaaa", "sample_admin", "missing")
    except KeyError as exc:
        assert exc.args == ("missing",)
    else:
        raise AssertionError("missing block must fail")
    assert snapshots == [("lineage_aaaaaaaaaaaa", "sample_admin")]


def test_get_lineage_isa_forwards_optional_block_selector(monkeypatch):
    from management_portal.society_service.isa import definition
    from management_portal.hatg.catalog.lineage_definition import DECLARATIONS

    calls = []
    monkeypatch.setattr(definition, "lineage_reads", lambda: type("Reads", (), {
        "get_lineage": staticmethod(lambda *args: calls.append(args) or {"revision": 17})
    })())
    args = {"lineage_id": "lineage_aaaaaaaaaaaa", "function_block_id": "fbi_aaaaaaaaaaaa"}
    invocation = type("Invocation", (), {
        "caller": "sample_admin",
        "argument": lambda _self, key: args.get(key),
    })()

    assert definition.get_lineage(invocation) == {"lineage": {"revision": 17}}
    assert calls == [("lineage_aaaaaaaaaaaa", "sample_admin", "fbi_aaaaaaaaaaaa")]
    declaration = next(item for item in DECLARATIONS if item.name == "GetLineage")
    selector = next(item for item in declaration.parameters if item.name == "function_block_id")
    assert selector.required is False
