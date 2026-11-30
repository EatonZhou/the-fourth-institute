"""Shared test fixtures for resident fork resource ack."""

from management_portal.society_service.lineage import reads as lineage_reads
from tests.support.isa_test_support import run
from tests.support.resident_creation_test_support import _append_conversation_turn


def fork_request(parent, mode="full"):
    recent_rounds = {"recent-5": 5, "recent-10": 10}.get(mode)
    for index in range(recent_rounds or 1):
        _append_conversation_turn(parent["resident_id"], index)
    arguments = {
        "lineage_id": parent["lineage_id"], "source_resident_id": parent["resident_id"],
        "title": "ACK fork", "fork_mode": mode,
    }
    if recent_rounds:
        arguments.update(fork_mode="recent", recent_rounds=recent_rounds)
    if mode == "message":
        arguments["message"] = {"message_id": f"msg_{1:032x}"}
    revision = lineage_reads.get_lineage(parent["lineage_id"], "sample_admin")["revision"]
    return lambda: run("ForkResident", arguments, key="fork-resource-ack", version={parent["lineage_id"]: revision})
