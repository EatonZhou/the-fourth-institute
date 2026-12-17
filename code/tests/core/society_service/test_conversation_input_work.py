"""Delivered turn inputs keep work on their exact Execution, on both public reads.

:module: platform.core
"""
from __future__ import annotations

from tests.support.family_test_support import set_test_members
from tests.support.cross_owner_storage_test_support import owners  # noqa: F401 - fixture dependencies

from tests.support.conversation_input_work_test_support import _message, delivered_work
import pytest
from types import SimpleNamespace

from management_portal.execution import execution_inputs
from management_portal.execution.appended_input_projection import materialize_delivered_input
from management_portal.execution.contracts import ExecutionInputControl
from management_portal.society_service.resident import conversation_stream as resident_conversation_stream, mailbox as resident_mailbox
from management_portal.society_service.resident.conversation_records import INPUT_STATE_CHANGED
from tests.support.cross_owner_storage_test_support import ACTOR
from tests.support.team_workflow_test_support import instruction, team  # noqa: F401
from tests.support.resident_mailbox_test_support import _queue






def _public_reads(team, rid, mid):
    state = instruction(team, "GetInputState", {"resident_id": rid, "message_id": mid})
    assert state.status == "committed", state.error
    snapshot = instruction(team, "GetConversation", {"resident_id": rid, "input_message_id": mid})
    assert snapshot.status == "committed", snapshot.error
    selected = next(item for item in snapshot.result["input_states"] if item["message_id"] == mid)
    assert selected["work"] == state.result["input_state"]["work"]
    return state.result["input_state"]


@pytest.mark.parametrize("status", ["running", "completed", "failed", "cancelled"])
def test_public_reads_separate_delivery_from_execution_work(team, delivered_work, status):
    rid, repo, store, main, appended, eid, turn = delivered_work
    delivered_at = repo.input_state(rid, appended)["updated_at"]
    if status != "running":
        store.finish_execution(eid, status=status, finished_at="2026-10-01T00:00:03Z")
    state = _public_reads(team, rid, appended)
    assert state["state"] == "completed"
    assert state["updated_at"] == delivered_at
    work = state["work"]
    assert work["state"] == status and work["kind"] == "appended"
    assert work["execution_id"] == eid and work["primary_message_id"] == main
    assert work["provider_turn_id"] == turn and work["delivery"] == "delivered"
    assert work["updated_at"]


def test_old_delivered_input_does_not_follow_a_retried_main_message(team, delivered_work):
    rid, _repo, store, main, appended, old, _turn = delivered_work
    store.finish_execution(old, status="failed", finished_at="2026-10-01T00:00:03Z")
    new = "execution-" + "b" * 24
    store.begin_execution(execution_id=new, agent_id=rid, actor_ref=ACTOR,
                          provider="codex", started_at="2026-10-01T00:01:00Z")
    execution_inputs.attach(store, new, [{"message_id": main, "role": "primary"}])
    work = _public_reads(team, rid, appended)["work"]
    assert (work["execution_id"], work["state"]) == (old, "failed")
    # A late notification for the old attempt cannot publish its primary's
    # failed outcome over the same main message now running in the retry.
    before = _repo.events_after(rid, 0)["cursor"]
    _repo.inputs.publish_execution_work(rid, old)
    states = [event["payload"]["input_state"] for event in _repo.events_after(rid, before)["events"]
              if event["event_type"] == INPUT_STATE_CHANGED]
    assert not any(state["message_id"] == main for state in states)


def test_work_completion_has_ordered_events_without_rewriting_input_terminal(team, delivered_work):
    rid, repo, store, _main, appended, eid, _turn = delivered_work
    before = repo.input_state(rid, appended)
    repo.inputs.publish_execution_work(rid, eid)
    running = repo.events_after(rid, 0)["cursor"]
    store.finish_execution(eid, status="completed", finished_at="2026-10-01T00:00:03Z")
    repo.inputs.publish_execution_work(rid, eid)
    changes = repo.events_after(rid, running)
    states = [event["payload"]["input_state"] for event in changes["events"]
              if event["event_type"] == INPUT_STATE_CHANGED
              and event.get("payload", {}).get("input_state", {}).get("message_id") == appended]
    assert len(states) == 1
    assert states[0]["state"] == "completed" and states[0]["work"]["state"] == "completed"
    assert states[0]["updated_at"] == before["updated_at"]
    assert states[0]["work"]["updated_at"] != before["work"]["updated_at"]
    # Reconnection or a late running callback consults the same current owner
    # fact, neither duplicating completion nor reviving the former running work.
    repo.inputs.publish_execution_work(rid, eid)
    assert repo.events_after(rid, changes["cursor"])["events"] == []
    assert repo.input_state(rid, appended)["updated_at"] == before["updated_at"]


def test_legacy_delivery_without_evidence_is_explicitly_unknown(team):
    rid = team.target["resident_id"]
    repo = resident_conversation_stream.get_repository()
    repo.append_message(rid, _message("msg_legacy_delivery"))
    repo.set_input_state(rid, "msg_legacy_delivery", "completed")
    work = _public_reads(team, rid, "msg_legacy_delivery")["work"]
    assert work == {"state": "unknown", "kind": "unknown", "delivery": "unknown", "updated_at": ""}


def test_unreserved_mailbox_queue_and_exact_withdrawal_are_not_unknown(team):
    rid, (_head, pending, _b, _c) = _queue(team)
    state = _public_reads(team, rid, pending)
    assert state["work"]["state"] == "queued"
    assert state["work"]["delivery"] == "pending"
    assert "execution_id" not in state["work"]
    stopped = instruction(team, "CancelInput", {"resident_id": rid, "message_id": pending})
    assert stopped.status == "committed", stopped.error
    state = instruction(team, "GetInputState", {"resident_id": rid, "message_id": pending}).result["input_state"]
    assert state["state"] == "cancelled" and state["work"]["state"] == "cancelled"
    assert state["work"]["delivery"] == "pending"
    # A request withdrawn before delivery leaves Chat entirely; retaining work
    # evidence must not resurrect its discarded body in a conversation page.
    snapshot = instruction(team, "GetConversation", {"resident_id": rid})
    assert snapshot.status == "committed", snapshot.error
    assert not any(message["message_id"] == pending for message in snapshot.result["messages"])


def test_unreserved_merged_withdrawal_freezes_member_cause(team):
    rid, (_head, a, b, _other) = _queue(team)
    merged = instruction(team, "MergeMailboxItems", {"resident_id": rid, "message_ids": [a, b]})
    assert merged.status == "committed", merged.error
    group = merged.result["group_message_id"]
    repo = resident_conversation_stream.get_repository()
    # An original's independently finished work is not a group withdrawal.
    repo.set_input_state(rid, b, "failed", error={"code": "independent_failure"})
    stopped = instruction(team, "CancelInput", {"resident_id": rid, "message_id": group})
    assert stopped.status == "committed", stopped.error
    state = instruction(team, "GetInputState", {"resident_id": rid, "message_id": a}).result["input_state"]
    assert state["state"] == state["work"]["state"] == "cancelled"
    assert state["work"]["primary_message_id"] == group
    assert state["work"]["delivery"] == "pending" and "execution_id" not in state["work"]
    assert state["error"]["grouped_into_message_id"] == group
    assert state["error"]["code"] == "queue_withdrawn"
    assert resident_mailbox._project_group_state(state, group, {
        "state": "running", "work": {"state": "running", "execution_id": "retry"},
    })["work"] == state["work"]
    independent = instruction(team, "GetInputState", {"resident_id": rid, "message_id": b}).result["input_state"]
    assert independent["state"] == "failed"
    assert independent["error"]["code"] == "independent_failure"
    assert independent["work"]["state"] == "unknown"


def test_delivered_input_emits_work_even_when_execution_stays_running(team, delivered_work):
    rid, repo, store, _main, _appended, eid, turn = delivered_work
    repo.inputs.publish_execution_work(rid, eid)
    mid = "msg_second_work_append"
    repo.append_message(rid, _message(mid))
    repo.set_input_state(rid, mid, "queued")
    source = store.chat_message_provenance(rid, mid)["segment_id"]
    control = ExecutionInputControl.new(execution_id=eid, actor=ACTOR, expected_turn_id=turn,
        source_segment_id=source, input=[{"type": "text", "text": "second append"}])
    materialize_delivered_input(store, {**control.to_payload(), "status": "delivered",
                                       "updated_at": "2026-10-01T00:00:04Z"})
    repo.set_input_state(rid, mid, "completed")
    before = repo.events_after(rid, 0)["cursor"]
    repo.inputs.publish_execution_work(rid, eid)
    updates = [event["payload"]["input_state"] for event in repo.events_after(rid, before)["events"]
               if event["event_type"] == INPUT_STATE_CHANGED]
    assert any(state["message_id"] == mid and state["work"]["state"] == "running" for state in updates)


def _legacy_turn_replacement(store, execution_id):
    # Historical multi-turn executions can still be read, though current
    # admission rejects a second turn on the same execution.
    with store.database.transaction() as connection:
        connection.execute("UPDATE executions SET provider_turn_id=%s WHERE execution_id=%s",
                           ("legacy-replacement", execution_id))


def test_turn_change_invalidates_previously_published_running_append(team, delivered_work):
    rid, repo, store, _main, appended, eid, _turn = delivered_work
    repo.inputs.publish_execution_work(rid, eid)
    before = repo.events_after(rid, 0)["cursor"]
    _legacy_turn_replacement(store, eid)
    repo.inputs.publish_execution_work(rid, eid)
    states = [event["payload"]["input_state"] for event in repo.events_after(rid, before)["events"]
              if event["event_type"] == INPUT_STATE_CHANGED]
    state = next(state for state in states if state["message_id"] == appended)
    assert state["work"]["state"] == "unknown"
    assert state["state"] == "completed"
    assert _public_reads(team, rid, appended)["work"]["state"] == "unknown"


def test_same_status_execution_callbacks_publish_turn_invalidation(delivered_work, monkeypatch):
    from management_portal.society_service.resident import execution_engine_domain as engine
    rid, repo, store, main, appended, eid, turn = delivered_work
    monkeypatch.setattr(engine, "_project_resident_execution_snapshot", lambda *_a, **_k: None)
    repo.state_store.put_resident_execution_record(rid, {
        "execution_id": eid, "user_message_id": main, "actor": ACTOR,
    })
    snapshots = []
    owner = type(repo.state_store.executions)
    observe = owner.observe_execution_inputs

    def count_reads(self, resident, execution):
        snapshots.append(execution)
        return observe(self, resident, execution)

    monkeypatch.setattr(owner, "observe_execution_inputs", count_reads)
    publications = []
    publish = repo.inputs.publish_execution_work

    def capture(owner, execution):
        publications.append(execution)
        return publish(owner, execution)

    monkeypatch.setattr(repo.inputs, "publish_execution_work", capture)
    boundary = []
    fresh = "msg_observer_fresh_append"

    def wait(_execution, **options):
        assert options["on_snapshot"]({"status": "running"})
        for seq in range(1, 11):
            options["on_events"]([{"sequence": seq, "type": "provider_event"}])
            assert options["on_snapshot"]({"status": "running", "scheduler": {"updated_at": str(seq)}})
        assert publications == [eid]
        assert snapshots == [eid]  # the ten cursor advances already returned the relevant facts
        boundary.append(repo.events_after(rid, 0)["cursor"])
        repo.append_message(rid, _message(fresh))
        repo.set_input_state(rid, fresh, "queued")
        source = store.chat_message_provenance(rid, fresh)["segment_id"]
        control = ExecutionInputControl.new(execution_id=eid, actor=ACTOR,
            expected_turn_id=turn, source_segment_id=source,
            input=[{"type": "text", "text": "observer append"}])
        materialize_delivered_input(store, {**control.to_payload(), "status": "delivered",
                                           "updated_at": "2026-10-01T00:00:04Z"})
        repo.set_input_state(rid, fresh, "completed")
        assert options["on_snapshot"]({"status": "running"})
        _legacy_turn_replacement(store, eid)
        assert options["on_snapshot"]({"status": "running"})
        store.finish_execution(eid, status="completed", finished_at="2026-10-01T00:00:05Z")
        assert options["on_snapshot"]({"status": "completed"})
        return {"status": "completed"}

    result = engine.wait_for_resident_execution(SimpleNamespace(wait=wait), execution_id=eid,
        actor=ACTOR, resident_id=rid, persist_messages=False)
    assert not result.get("projection_errors")
    states = [event["payload"]["input_state"] for event in repo.events_after(rid, boundary[0])["events"]
              if event["event_type"] == INPUT_STATE_CHANGED]
    assert any(state["message_id"] == appended and state["work"]["state"] == "unknown" for state in states)
    assert [state["work"]["state"] for state in states
            if state["message_id"] == fresh and "work" in state] == ["running", "unknown"]
    assert any(state["message_id"] == main and state["work"]["state"] == "completed" for state in states)


def test_mailbox_does_not_steal_an_independent_terminal_or_bound_attempt():
    old = {"state": "completed", "kind": "appended", "execution_id": "old",
           "primary_message_id": "main", "delivery": "delivered", "updated_at": "old-time"}
    other = {**old, "state": "running", "execution_id": "new", "updated_at": "new-time"}
    for state in ("completed", "failed", "cancelled", "running"):
        projected = resident_mailbox._project_group_state(
            {"state": state, "work": old}, "group", {"state": "running", "work": other})
        assert projected["work"] == old


def test_family_preserves_worker_work_on_both_read_surfaces(team, delivered_work):
    from management_portal.society_service.family import facade as family_facade
    from tests.support.family_test_support import set_role

    rid, repo, _store, _main, appended, _eid, _turn = delivered_work
    facade = team.source["resident_id"]
    set_role(facade, family_id="fbi_work_projection", actor=ACTOR)
    set_role(rid, family_id="fbi_work_projection", role="member", actor=ACTOR)
    set_test_members(facade, [rid])
    root = "msg_facade_work"
    repo.append_message(facade, _message(root))
    repo.set_input_state(facade, root, "queued")
    family_facade.complete_relay((facade, root), rid, appended)
    work = _public_reads(team, facade, root)["work"]
    assert work == repo.input_state(rid, appended)["work"]
    snapshot = instruction(team, "GetConversation", {"resident_id": facade, "input_message_id": root})
    request = next(message for message in snapshot.result["messages"] if message["message_id"] == root)
    assert request["relay"]["work"] == work


def test_snapshot_resolves_visible_input_work_in_one_batch(team, monkeypatch):
    rid = team.target["resident_id"]
    repo = resident_conversation_stream.get_repository()
    identities = ["msg_work_page_" + str(index) for index in range(12)]
    for identity in identities:
        repo.append_message(rid, _message(identity))
        repo.set_input_state(rid, identity, "completed")
    calls = []
    original = repo.agent_data.input_work_states

    def read(agent, selected):
        calls.append((agent, list(selected)))
        return original(agent, selected)

    monkeypatch.setattr(repo.agent_data, "input_work_states", read)
    snapshot = instruction(team, "GetConversation", {"resident_id": rid, "history_limit": 12})
    assert snapshot.status == "committed", snapshot.error
    assert len(calls) == 1
    assert calls[0][0] == rid and set(calls[0][1]) == set(identities)


def test_work_publication_uses_locked_transaction_and_rolls_back_with_event(delivered_work, monkeypatch):
    from management_portal.execution import transaction_facts

    rid, repo, store, _, _, eid, _ = delivered_work
    before = repo.current_projection(rid)["cursor"]
    observed = []
    read = transaction_facts.execution_input_work_states
    db = repo.state_store.database

    def guarded(connection, owner, execution):
        assert connection.in_transaction and connection is db._current_connection()
        observed.append((owner, execution))
        return read(connection, owner, execution)

    def forbidden(*args, **kwargs):
        pytest.fail("Work publication cannot wait on Chat RPC or raise another delivery alert")

    with monkeypatch.context() as m:
        m.setattr(transaction_facts, "execution_input_work_states", guarded)
        for name in ("execution_input_work_states", "chat_final_replies_many", "chat_message_headers"):
            m.setattr(repo.agent_data, name, forbidden)
        with pytest.raises(RuntimeError, match="roll back publication"):
            with db.transaction():
                repo.inputs.publish_execution_work(rid, eid)
                assert repo.current_projection(rid)["cursor"] > before
                raise RuntimeError("roll back publication")
        assert repo.current_projection(rid)["cursor"] == before
        repo.inputs.publish_execution_work(rid, eid)
    assert observed == [(rid, eid)] * 2
    assert repo.current_projection(rid)["cursor"] > before
