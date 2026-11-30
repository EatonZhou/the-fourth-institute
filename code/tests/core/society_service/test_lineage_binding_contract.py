"""Authored program wires accept only the current binding kinds and ports.

:module: lineage.service
"""
import pytest

from management_portal.society_service import blackboard_storage; from management_portal.society_service.graph import graph_storage; from management_portal.society_service.lineage import program as lineage_program, program_vocabulary as lineage_program_vocabulary
from tests.support.family_familize_test_support import lineage, future_creation_store, resident  # noqa: F401


def test_binding_contract_rejects_deleted_edges_and_reference_ports(lineage):
    """程序连线拒绝已删除的 inspect 连线、反向 watch 和 reference 端口"""
    a = resident(lineage, "Subject")
    nodes = [{"id": a}]
    event = {"id": "event_source_observer", "kind": "event_source", "config": {"event_type": "resident.work_finished"}}
    assert set(graph_storage.WIRE_TYPES) | {blackboard_storage.ATTACH_KIND} == lineage_program_vocabulary.PROGRAM_WIRE_KINDS
    for wire in (
        {"kind": "inspect", "source": a, "target": a},
        {"kind": "watch", "source": a, "target": event["id"]},
        {"kind": "watch", "source": event["id"], "target": a, "target_port": "reference"},
    ):
        with pytest.raises(ValueError):
            lineage_program.normalize_program({"components": [event], "wires": [{"id": "wire_test", **wire}]}, lineage_nodes=nodes)
