"""Bounded, actor-specific discovery of direction outputs.

:module: workflow.project
:design: decision_9d15ae2053c4
"""
from types import SimpleNamespace

from management_portal import resources
from management_portal.features.projects import map_web_isa


def test_map_keeps_the_first_thirty_newest_per_direction_across_pages(monkeypatch):
    calls = []
    related = [{"kind": "related", "target_id": "A"}]
    both = [*related, *related, {"kind": "related", "target_id": "B"}]
    materialized = []

    class Row(dict):
        def get(self, key, default=None):
            if key == "title":
                materialized.append(self["resource_id"])
            return super().get(key, default)

    rows = [Row({"resource_id": f"skill_{i:012x}", "source": {"modified_at": "2026-01-01"},
                 "attributes": {"relations": related}}) for i in range(5001)]
    rows[0]["source"] = {"modified_at": ""}
    rows[-1]["source"] = {"modified_at": "2026-02-01"}
    rows[-1]["attributes"] = {"relations": both, "version": {"updated_by": {"user": "alice"}}}

    def query(*, actor, projects, limit, offset, include_attributes):
        assert (actor, projects, include_attributes) == ("reader", ["P"], True)
        calls.append(offset)
        return {"resources": rows[offset:offset + limit], "total": len(rows)}

    monkeypatch.setattr(resources, "get_resource_service", lambda: SimpleNamespace(query=query))
    assert map_web_isa._outputs("P", set(), "reader") == {"outputs": {}, "output_counts": {}}
    projection = map_web_isa._outputs("P", {"A", "B", "C"}, "reader")
    outputs = projection["outputs"]
    assert projection["output_counts"] == {"A": 5001, "B": 1, "C": 0}
    assert calls == [0, 5000]
    assert set(outputs) == {"A", "B"}
    assert [r["resource_id"] for r in outputs["A"]] == [r["resource_id"] for r in [rows[-1], *rows[1:30]]]
    assert outputs["B"] == outputs["A"][:1]
    assert outputs["B"][0]["modified_by"] == "alice"
    assert len(materialized) <= 33  # First 30, one replacement and the final two-direction hit.
