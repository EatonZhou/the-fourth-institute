"""Crash boundaries for Society post-commit work.

:module: lineage.team
"""
from tests.support.resident_lifecycle_operations_test_support import task_relation
from tests.support import society_publication_test_support as pub
import pytest

from management_portal.society_service import followup_handlers, followup_tasks
from management_portal.society_service.state_store import get_lineage_data_store
from tests.support.resident_creation_test_support import future_creation_store


def test_rollback_restart_duplicate_and_expiry(future_creation_store, monkeypatch):
    db = get_lineage_data_store().database
    calls = []
    monkeypatch.setattr(followup_handlers, "_apply", lambda key, op, facts: calls.append((op, facts)))
    with pytest.raises(ValueError):
        with db.transaction() as c:
            key = followup_tasks.stage(c, "test", "one", resident_id="resident_111111111111")
            raise ValueError("rollback")
    pub.followup(key)
    assert calls == []
    with db.transaction() as c:
        assert key == followup_tasks.stage(c, "test", "one", resident_id="resident_111111111111")
    pub.followup(key)
    pub.followup(key)
    assert calls == [("test", {"resident_id": "resident_111111111111"})]
    with db.transaction() as c:
        key = followup_tasks.stage(c, "test", "two")
    pub.followup(key, "deadline exceeded")
    pub.followup(key, "deadline exceeded")
    pub.followup(key)
    with db.read() as c:
        assert pub.tasks.store.read_task(c,followup_tasks.KIND,key)["last_error"] == "deadline exceeded"
    assert len(calls) == 1


@pytest.mark.parametrize("error", [RuntimeError, SystemExit])
def test_failed_branch_compensation_survives_worker_restart(future_creation_store, monkeypatch, error):
    from management_portal.society_service.lineage import branches, resident_nodes
    from management_portal.society_service.resident import record_domain, lifecycle_steps_domain
    from tests.support.principal_hierarchy_test_support import family
    from tests.support.resident_creation_test_support import _new_session_payload, _append_conversation_turn

    lid = family("Fork rollback")["lineage_id"]
    source = resident_nodes.create_lineage_resident(lid, _new_session_payload("source"), "sample_admin")["resident"]
    _append_conversation_turn(source["resident_id"], 0)
    children = []
    inline_attempts = []
    if error is RuntimeError:
        # Stop at the durable handoff, after the failing fork has committed
        # compensation but before its best-effort post-commit runner consumes it.
        monkeypatch.setattr(lifecycle_steps_domain, "resume_resident_lifecycle_operation", inline_attempts.append)
    def fail(*args, **kwargs):
        children.append(args[5])
        raise error("attachment interrupted")
    monkeypatch.setattr(branches, "_attach_lineage_branch", fail)
    with pytest.raises(error, match="attachment interrupted"):
        branches.fork_lineage_resident(lid, {"source": source["resident_id"], "fork_mode": "full"}, "sample_admin")
    rid, = children
    ops = record_domain.lifecycle_operations()
    if error is SystemExit:
        pub.followup(followup_tasks.task_key("branch_attachment", rid))
    assert ops.pending(rid)
    with ops.store.database.read() as c:
        key = c.execute(f"SELECT operation_id FROM {task_relation()} WHERE resident_id=%s", (rid,)).fetchone()[0]
    if error is RuntimeError:
        assert inline_attempts == [key]
    errors = []
    def apply(step_id, step):
        try:
            lifecycle_steps_domain.apply_resident_lifecycle_step(step_id, step)
        except Exception as exc:
            errors.append(exc)
            raise
    result = ops.run(key, apply)
    if errors:
        raise errors[0]
    assert result == rid
    if error is RuntimeError:
        assert not ops.pending(rid)
    assert record_domain.find_resident(rid) is None
    assert record_domain.find_resident(source["resident_id"])


def test_owner_callback_defers_external_work(future_creation_store, monkeypatch):
    monkeypatch.setattr(followup_handlers, "_apply", lambda *args: 12)
    db = get_lineage_data_store().database
    key = db.write(lambda c: followup_tasks.stage(c,"test","retry"))
    assert pub.followup(key) == 12
    with db.read() as c:
        row = pub.tasks.store.read_task(c, followup_tasks.KIND, key)
        assert row["state"] == "queued" and row["attempts"] == 1
