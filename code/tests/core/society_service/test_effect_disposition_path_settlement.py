"""Manual Effect disposition also settles its exact queued Trigger Path delivery.

:module: platform.core
"""
from __future__ import annotations


import pytest

from management_portal.hatg.contracts import InstructionError
from management_portal.society_service.graph import disposition as effect_disposition, paths as trigger_paths; from management_portal.society_service.lineage import domain as lineage_domain
from management_portal.society_service.family import recovery as family_recovery; from management_portal.society_service.lineage import failure_notifications as lineage_failure_notifications
from management_portal.society_service.lineage import effect_script_journal as journal
from management_portal.society_service.graph import path_storage as storage
from management_portal.society_service.state_store import get_lineage_data_store
from tests.support.effect_unknown_outcome_hold_test_support import SOURCE, _drain, _pending, _receipt, _setup
from tests.support.lineage_primitives_test_support import ACTOR, primitive_store  # noqa: F401


def _hold(monkeypatch):
    lineage_id, calls = _setup(monkeypatch, [lambda: _receipt(replayed=True)])
    lineage_domain.emit_program_manual_event(lineage_id, {"event_source_id": SOURCE}, ACTOR)
    pending = _pending(lineage_id)
    assert len(pending) == 1 and pending[0]["recovery_blocked"]["requires_resolution"]
    delivery = pending[0]
    key = delivery["recovery_blocked"]["activation_key"]
    path_id = delivery["event"]["payload"]["trigger_path_id"]
    return lineage_id, key, path_id, delivery, calls


def _paths(lineage_id):
    with get_lineage_data_store().database.read() as connection:
        return {row["trigger_path_id"] for row in connection.execute(
            "SELECT trigger_path_id FROM trigger_paths WHERE lineage_id=%s", (lineage_id,),
        ).fetchall()}


@pytest.mark.parametrize("status,terminal", [("failed", "failed"), ("succeeded", "completed")])
def test_disposition_settles_delivery_and_path(primitive_store, monkeypatch, status, terminal):
    lineage_id, key, path_id, _, calls = _hold(monkeypatch)
    before = trigger_paths.get(lineage_id, path_id)
    assert before["status"] == "active" and len(before["deliveries"]) == 1
    paths_before = _paths(lineage_id)

    effect = effect_disposition.resolve(lineage_id, key, status, ACTOR, note="isolated outcome inspection")

    assert effect["status"] == status
    assert _pending(lineage_id) == []
    assert calls == ["GetLineage"]
    after = trigger_paths.get(lineage_id, path_id)
    step, = after["steps"]
    assert (step["kind"], step["status"]) == ("effect", terminal)
    assert after["status"] == terminal and after["finished_at"]
    assert step["finished_at"]
    assert _paths(lineage_id) == paths_before

    repeated = effect_disposition.resolve(lineage_id, key, status, ACTOR, note="must not replace prior note")
    assert repeated == effect
    assert trigger_paths.get(lineage_id, path_id) == after
    assert _drain(lineage_id)["attempted_count"] == 0
    assert calls == ["GetLineage"]


def test_disposition_leaves_later_event_on_same_wire(primitive_store, monkeypatch):
    lineage_id, key, path_id, delivery, calls = _hold(monkeypatch)
    lineage_domain.emit_program_manual_event(lineage_id, {"event_source_id": SOURCE}, ACTOR)
    later = next(item for item in _pending(lineage_id) if item["event"]["id"] != delivery["event"]["id"])
    other_path_id = later["event"]["payload"]["trigger_path_id"]
    before = trigger_paths.get(lineage_id, other_path_id)
    effect_disposition.resolve(lineage_id, key, "failed", ACTOR)
    assert _pending(lineage_id) == [later]
    assert trigger_paths.get(lineage_id, other_path_id) == before
    assert trigger_paths.get(lineage_id, path_id)["status"] == "failed"
    assert calls == ["GetLineage", "GetLineage"]


def test_conflicting_disposition_preserves_outcome(primitive_store, monkeypatch):
    lineage_id, key, path_id, _, _ = _hold(monkeypatch)
    first = effect_disposition.resolve(lineage_id, key, "failed", ACTOR)
    before = trigger_paths.get(lineage_id, path_id)
    with pytest.raises(InstructionError) as error:
        effect_disposition.resolve(lineage_id, key, "succeeded", ACTOR)
    assert error.value.code == "instruction.conflict"
    assert journal.load(lineage_id, key) == first
    assert trigger_paths.get(lineage_id, path_id) == before


@pytest.mark.parametrize("other_failure", [False, True])
def test_manual_disposition_only_alerts_for_independent_failure(primitive_store, monkeypatch, other_failure):
    lineage_id, key, path_id, _, _ = _hold(monkeypatch)
    notices, routing_failures = [], []
    monkeypatch.setattr(lineage_failure_notifications, "notify", lambda *a, **kw: notices.append(kw))
    monkeypatch.setattr(family_recovery, "routing_failed", lambda *a, **kw: routing_failures.append(kw))
    if other_failure:
        path = trigger_paths.get(lineage_id, path_id)
        with get_lineage_data_store().database.transaction() as connection:
            step = storage.admit_step(connection, trigger_path_id=path_id, node_id="wire_other_failure",
                                      kind="operator", activation_key="other", created_at=path["occurred_at"])
            storage.transition_step(connection, step, status="failed", at=path["occurred_at"])
    effect = effect_disposition.resolve(lineage_id, key, "failed", ACTOR)
    after = trigger_paths.get(lineage_id, path_id)
    step = next(s for s in after["steps"] if s["kind"] == "effect")
    assert step["result"]["disposition"] == effect["disposition"]
    effect_disposition.resolve(lineage_id, key, "failed", ACTOR)
    assert len(notices) == len(routing_failures) == int(other_failure)
    if other_failure:
        assert notices[0]["subject"] == "operator:wire_other_failure"


def test_old_unobserved_call_waits_for_manual_disposition(primitive_store, monkeypatch):
    lineage_id, key, path_id, _, calls = _hold(monkeypatch)
    assert trigger_paths.get(lineage_id, path_id)["status"] == "active"
    store = get_lineage_data_store()
    with store.effect_work.transaction(lineage_id, key) as record:
        record["updated_at"] = "2000-01-01T00:00:00Z"
    journal.recover_orphaned_activations()
    assert trigger_paths.get(lineage_id, path_id)["status"] == "active"
    effect_disposition.resolve(lineage_id, key, "failed", ACTOR)
    assert trigger_paths.get(lineage_id, path_id)["status"] == "failed"
    assert calls == ["GetLineage"]
