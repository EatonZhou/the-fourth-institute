"""Shared test fixtures for hatg move resident."""

from __future__ import annotations
import pytest
from management_portal.society_service.lineage import reads as lineage_reads, resident_nodes as lineage_resident_nodes; from management_portal.society_service.resident import domain as resident_domain
from management_portal.society_service.resident import record_domain as resident_record_domain
from management_portal.society_service import project_folders
from tests.support.isa_test_support import ACTOR, reset_kernels, run
from tests.support.resident_creation_test_support import _new_session_payload, future_creation_store


@pytest.fixture
def teams(future_creation_store, monkeypatch):  # noqa: F811 - pytest fixture
    monkeypatch.setattr(project_folders, "project_root_for_id", lambda _: future_creation_store)
    reset_kernels()
    source = resident_domain.register_resident(_new_session_payload("Source"), ACTOR)
    target = resident_domain.register_resident(_new_session_payload("Target"), ACTOR)
    member = lineage_resident_nodes.create_lineage_resident(
        source["lineage_id"], _new_session_payload("Existing member"), ACTOR,
    )["resident"]
    yield source, target, member
    reset_kernels()


def graph(record):
    return lineage_reads.get_lineage(record["lineage_id"], ACTOR)


def request(teams, key="move-one"):
    """One MoveResident call; it carries no Lineage version precondition."""

    _source, target, member = teams
    return {
        "instruction": "MoveLineageObjects",
        "key": key,
        "arguments": {"lineage_id": _source["lineage_id"], "object_ids": [member["resident_id"]], "target_lineage_id": target["lineage_id"]},
    }


def execute(call, actor=ACTOR, entry="web"):
    return run(call["instruction"], call["arguments"], actor=actor, key=call.get("key", ""),
               entry=entry)


def failure(call, **options) -> dict:
    result = execute(call, **options)
    assert result.status == "failed", result
    return result.error


def unchanged(teams, before):
    source, target, member = teams
    assert [graph(source), graph(target)] == before
    assert resident_domain.resolve_resident_identity(member["resident_id"], ACTOR)["lineage_id"] == source["lineage_id"]
    assert not resident_record_domain.lifecycle_operations().pending(member["resident_id"])
