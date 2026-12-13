"""Resident terminal facts survive rollback, process loss and partial observer failure."""
from tests.support import society_publication_test_support as pub
from datetime import datetime, timezone

import pytest
from tests.support.resident_execution_test_support import resident_record  # noqa: F401 - fixture

from management_common.tasks import store as business_tasks_store
from management_portal.society_service import terminal_handlers, terminal_outbox as outbox
from management_portal.society_service.state_store import get_lineage_data_store


def test_terminal_outbox_transaction_replay_and_observer_failure(monkeypatch):
    business_tasks_store.install()
    db = get_lineage_data_store().database
    rid = "resident_0123456789ab"
    facade = "resident_1123456789ab"
    job = dict(execution_id="run", user_message_id="msg", actor="alice", lineage_id="lineage_home",
               business_ref="family", authorization_prompt="private")
    at = datetime.now(timezone.utc).isoformat()
    monkeypatch.setattr(outbox, "_subjects", lambda *_: {rid: "msg", facade: "relay"})
    monkeypatch.setattr(outbox, "terminal_observers", lambda _, subject, event: {
        "lineage_external": [subject], "lineage_home": ["system"]})

    def produce(c):
        outbox.enqueue_terminal(c, rid, job, "completed", at)

    def rows():
        with db.read() as c:
            return {r["task_id"]: r["payload"] for r in pub.active(outbox.KIND)}

    with pytest.raises(RuntimeError):
        def abort(c):
            produce(c)
            raise RuntimeError("rollback")
        db.write(abort)
    assert not rows()
    with business_tasks_store.database().read() as c:
        assert not c.execute("SELECT 1 FROM tasks WHERE kind=%s",(outbox.KIND,)).fetchone()
    db.write(produce)
    pending = rows()
    assert sorted(r["observer"] for r in pending.values()) == [
        "event", "event", "event", "feature", "lineage", "profiles", "resource_changes", "summary"]
    assert "private" not in str(pending)
    failed = next(k for k,r in pending.items() if r.get("source") == facade)
    seen = []
    def deliver(item):
        if item == pending[failed]:
            raise OSError("observer unavailable")
        seen.append(item)
    monkeypatch.setattr(terminal_handlers, "_deliver", deliver)
    summary = next(k for k,r in pending.items() if r["observer"] == "summary")
    assert pub.terminal(failed) == 1
    pub.terminal(summary)
    for key in pending:
        if key == failed:
            with pytest.raises(OSError):
                pub.terminal(key)
        else:
            pub.terminal(key)
    db.write(produce)
    assert list(rows()) == [failed]
    pub.terminal(failed, "observer unavailable")
    pub.terminal(failed, "other")
    pub.terminal(failed)
    with db.read() as c:
        assert c.execute(f"SELECT last_error FROM {pub.tasks.table()} WHERE kind='society.resident_terminal' AND state='failed'").fetchone()[0] == "observer unavailable"
    assert len(seen) == len(pending)-1


def test_failed_confirmation_backfill_uses_committed_chat_and_verified_owner(monkeypatch):
    from types import SimpleNamespace
    from management_common.resource.turn_artifacts import segment_id
    from management_portal.execution.agent_data.data_store import get_agent_data_store
    from management_portal.resources.content_changes import ContentChangeStore
    from management_portal.resources.service import ResourceService
    from management_portal.society_service.resident import resource_changes, conversation_stream
    from tests.core.resources.test_content_retention import ACTOR, add

    receipt_store = ContentChangeStore()
    change = add(receipt_store)
    agent = get_agent_data_store()
    agent.ensure_agent(ACTOR, actor_ref=ACTOR)
    at = datetime.now(timezone.utc).isoformat()
    agent.begin_execution(execution_id="e", agent_id=ACTOR, actor_ref=ACTOR, provider="codex", started_at=at)
    assert resource_changes.backfill() == 0
    assert resource_changes.reconcile(None, ACTOR, "e") == 30
    agent.finish_execution("e", status="failed", finished_at=at)
    assert resource_changes.backfill() == 1
    assert resource_changes.backfill(apply=True) == 1
    assert resource_changes.backfill(apply=True) == 1
    db = get_lineage_data_store().database
    with db.read() as c:
        task, = c.execute(f"SELECT task_id FROM {pub.tasks.table()} WHERE kind='society.resident_terminal'").fetchall()
    key = task[0]
    segment = segment_id("e", ACTOR)
    part = {"type": "resource_changes", "segment_id": segment, "execution_id": "e",
            "changes": [{"change_id": change}]}
    chat = {}
    data = SimpleNamespace(chat_message=lambda *_: chat.get("row"), operation_record=lambda _: {"content": part})
    monkeypatch.setattr(conversation_stream, "get_repository", lambda: SimpleNamespace(agent_data=data))
    # This execution only has Agent facts. The scheduler has no live request for it.
    service = object.__new__(ResourceService)
    monkeypatch.setattr(resource_changes, "get_resource_service", lambda: SimpleNamespace(
        execution_content_changes=lambda eid, actor: receipt_store.for_execution(eid, actor),
        content_changes_committed=service.content_changes_committed))
    with pytest.raises(RuntimeError, match="message_missing"):
        pub.terminal(key)
    chat["row"] = {"message_id": "msg_" + segment.removeprefix("segment_"), "role": "agent",
                   "author_id": ACTOR, "execution_id": "e", "content_parts": [part]}
    from management_portal.society_service.resident.conversation_records import message_from_storage
    assert "execution_id" not in message_from_storage(chat["row"])

    pub.terminal(key)
    pub.terminal(key)
    assert resource_changes.backfill() == 0


def test_registered_in_cold_business_task_discovery(monkeypatch):
    from management_portal.features.registry import contributions
    registered = []
    monkeypatch.setattr(terminal_handlers.task_runtime, "register", lambda *args, **kwargs: registered.append(args))
    dict(contributions("business_tasks.handlers.SocietyService"))["society"]()
    assert (outbox.KIND, terminal_handlers.run, terminal_handlers.settle_terminal) in registered
    assert {pub.tasks.PROJECTION, pub.tasks.DELIVERY, pub.tasks.RELEASE, "society.followup"} <= {
        kind for kind, *_ in registered
    }


def test_completion_marker_rolls_back_when_an_observer_cannot_be_enqueued(resident_record, monkeypatch):
    from management_portal.society_service.resident import execution_work
    rid = resident_record["resident_id"]
    eid = "execution-" + "a" * 24
    job = dict(execution_id=eid, user_message_id="message_atomic", actor="CASE-A",
               submitted_at="2026-12-04T00:00:00Z")
    execution_work.write(resident_record, job)
    job["completion_applied_execution_id"] = eid
    job["completion_applied_at"] = "2026-12-04T00:01:00Z"
    enqueue = pub.tasks.store.enqueue
    def fail_second(connection, **kwargs):
        if kwargs["task_id"] == outbox._task_id(eid, "profiles", {}):
            raise RuntimeError("simulated outbox failure")
        return enqueue(connection, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(pub.tasks.store, "enqueue", fail_second)
        with pytest.raises(RuntimeError, match="simulated outbox failure"):
            execution_work.write(resident_record, job)
    assert not execution_work.read(resident_record).get("completion_applied_at")
    db = get_lineage_data_store().database
    with db.read() as c:
        assert not c.execute(f"SELECT 1 FROM {pub.tasks.table()} WHERE kind='society.resident_terminal'").fetchone()
    execution_work.write(resident_record, job)
    with db.read() as c:
        fact = c.execute(f"SELECT payload FROM {pub.tasks.table()} WHERE kind='society.resident_terminal' AND payload->>'observer'='summary'").fetchone()[0]
    assert fact["fact"]["resident_id"] == rid
    assert fact["fact"]["completed_at"] == execution_work.read(resident_record)["completion_applied_at"]
