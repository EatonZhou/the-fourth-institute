"""Crash boundaries for Society post-commit work.

:module: lineage.team
"""
import pytest

from management_portal.society_service import followup_tasks
from management_portal.society_service.state_store import get_lineage_data_store
from tests.support.resident_creation_test_support import future_creation_store


def test_rollback_restart_duplicate_and_expiry(future_creation_store, monkeypatch):
    db = get_lineage_data_store().database
    calls = []
    monkeypatch.setattr(followup_tasks, "_apply", lambda key, op, facts: calls.append((op, facts)))
    with pytest.raises(ValueError):
        with db.transaction() as c:
            key = followup_tasks.stage(c, "test", "one", resident_id="resident_111111111111")
            raise ValueError("rollback")
    followup_tasks.consume(key)
    assert calls == []
    with db.transaction() as c:
        assert key == followup_tasks.stage(c, "test", "one", resident_id="resident_111111111111")
    followup_tasks.consume(key)
    followup_tasks.consume(key)
    assert calls == [("test", {"resident_id": "resident_111111111111"})]
    with db.transaction() as c:
        key = followup_tasks.stage(c, "test", "two")
    followup_tasks.consume(key, "deadline exceeded")
    followup_tasks.consume(key, "deadline exceeded")
    followup_tasks.consume(key)
    with db.read() as c:
        assert c.execute("SELECT failure FROM society_followups WHERE task_id=%s", (key,)).fetchone()[0] == "deadline exceeded"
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
    def fail(*args, **kwargs):
        children.append(args[5])
        raise error("attachment interrupted")
    monkeypatch.setattr(branches, "_attach_lineage_branch", fail)
    with pytest.raises(error, match="attachment interrupted"):
        branches.fork_lineage_resident(lid, {"source": source["resident_id"], "fork_mode": "full"}, "sample_admin")
    rid, = children
    ops = record_domain.lifecycle_operations()
    if error is SystemExit:
        followup_tasks.consume(followup_tasks.task_key("branch_attachment", rid))
    assert ops.pending(rid)
    with ops.store.database.read() as c:
        key = c.execute("SELECT operation_id FROM resident_lifecycle_operations WHERE resident_id=%s", (rid,)).fetchone()[0]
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
    assert record_domain.find_resident(rid) is None
    assert record_domain.find_resident(source["resident_id"])


def test_full_quota_sync_removes_only_tombstoned_bindings(monkeypatch):
    from contextlib import nullcontext
    from unittest.mock import Mock
    from management_portal.society_service.resident import catalog, storage, input_queue_domain as queue
    conn = Mock()
    dead, live = "resident_111111111111", "resident_222222222222"
    conn.execute.return_value = [{"resident_id": dead}]
    source = Mock()
    source.state_store.database.read.return_value = nullcontext(conn)
    monkeypatch.setattr(catalog, "get_catalog", lambda: source)
    monkeypatch.setattr(storage, "quota_override_resident_ids", lambda c: [live])
    policy = {"binding_id": "resident:" + live, "revision": 3, "enabled": True}
    source.get_many.return_value = [{"resident_id": live, "quota_reserve_override": policy}]
    port = Mock()
    monkeypatch.setattr(queue, "execution_port", port)
    assert queue.sync_resident_quota_overrides()
    port.configure_binding_quota_overrides.assert_called_once_with([policy])
    port.forget_binding_quota_overrides.assert_called_once_with(["resident:" + dead])


def test_web_callbacks_dispatch_to_society_by_task_id(future_creation_store, monkeypatch):
    from unittest.mock import Mock
    from management_common import society_rpc_client
    from management_portal.resources import business_tasks_runtime
    from management_portal.society_service.server import SocietyServiceServer

    monkeypatch.setattr(business_tasks_runtime, "_HANDLERS", {})
    followup_tasks.register()
    run, expire = business_tasks_runtime._HANDLERS[followup_tasks.KIND]
    server = Mock()
    def request(socket, method, params, **kwargs):
        return SocietyServiceServer.dispatch(server, method, params)
    monkeypatch.setattr(society_rpc_client, "request_society", request)
    monkeypatch.setattr(followup_tasks, "_apply", lambda *args: 12)
    db = get_lineage_data_store().database
    with db.transaction() as c:
        key = followup_tasks.stage(c, "test", "rpc")
    assert run(key, {}) == 12
    expire(key, {}, "deadline expired in isolated test")
    assert run(key, {}) is None
    with db.read() as c:
        assert c.execute("SELECT failure FROM society_followups WHERE task_id=%s", (key,)).fetchone()[0] == "deadline expired in isolated test"
