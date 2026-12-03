"""
:importance: P1
:design: decision_71aa039e3211


:module: platform.core
"""
from concurrent.futures import ThreadPoolExecutor
import secrets
from types import SimpleNamespace

import pytest

from management_common.portal.database import portal_database
from management_portal.society_service.graph import path_storage as paths


AT = "2026-10-14T00:00:00Z"


@pytest.fixture
def database(monkeypatch):
    database = portal_database(schema="path_test_" + secrets.token_hex(4))
    from management_portal.society_service import state_store
    monkeypatch.setattr(state_store, "get_lineage_data_store", lambda: SimpleNamespace(database=database))
    monkeypatch.setattr(paths, "failure_notification_port", SimpleNamespace(
        finished_items_in=lambda *args: {}, drain_path=lambda *args: None,
    ))
    with database.install_schema() as connection:
        paths.create_schema(connection)
    yield database
    database.write(lambda connection: connection.execute(
        "DROP TABLE trigger_path_work,trigger_path_steps,trigger_paths"
    ))
    database.close()


def begin(connection, occurrence="event-one", **changes):
    values = dict(lineage_id="lineage-one", root_kind="event", occurrence_id=occurrence,
                  root_node_id="event-source", cause_kind="input", cause_id="message-one",
                  occurred_at=AT, input={"prompt": "inspect"})
    return paths.begin(connection, **(values | changes))


def resident(connection, path, node="resident-one", activation="delivery-one", predecessors=()):
    return paths.admit_step(connection, trigger_path_id=path, node_id=node, kind="resident",
                            activation_key=activation, created_at=AT, input_message_id=activation,
                            predecessors=predecessors)


def test_occurrence_identity_and_conflicting_redelivery(database):
    """同一事件并发开启只得到一条触发路径，原因不同的重投被拒绝"""
    with ThreadPoolExecutor(max_workers=4) as pool:
        identities = list(pool.map(lambda _: database.write(begin), range(12)))
    assert len(set(identities)) == 1
    with database.transaction() as connection:
        second = begin(connection, "event-two")
        assert second != identities[0]
        effect = begin(connection, "event-one", root_kind="effect", root_node_id="effect-one")
        assert effect != identities[0]
    with pytest.raises(ValueError, match="Conflicting"):
        database.write(lambda connection: begin(connection, cause_id="different-input"))


def test_fanout_fanin_and_resident_boundary(database):
    """步骤记录单个前驱；仍在等待的分支阻止收尾。"""
    with database.transaction() as c:
        path = begin(c)
        first = paths.admit_step(c, trigger_path_id=path, kind="effect", node_id="effect-one",
                                 activation_key="activation", created_at=AT, predecessors=[("", "root-wire")])
        leaf = resident(c, path, predecessors=[(first, "wire")])
        with pytest.raises(ValueError, match="stops at a Resident"):
            resident(c, path, "another", predecessors=[(leaf, "wire-two")])
        work = paths.work_in(c, path)
        work.update(dispatch_done=True, deliveries={"delivery": {"cursor": "cursor"}})
        paths.save_work_in(c, path, work)
        paths.transition_step(c, first, at=AT, status="completed")
        paths.transition_step(c, leaf, at=AT, status="running")
        paths.transition_step(c, leaf, at=AT, status="completed")
        work = paths.work_in(c, path)
        assert set(work["steps"]) == {leaf}
        assert work["steps"][leaf]["status"] == "completed"
        assert paths.read(c, path)["revision"] == work["revision"]
        assert c.execute("SELECT revision FROM trigger_paths WHERE trigger_path_id=%s", (path,)).fetchone()[0] == 1
        work["deliveries"].clear()
        assert paths.save_work_in(c, path, work) == "completed"
        assert paths.work_in(c, path) is None
        assert paths.read(c, path)["edges"] == [{"source_step_id": first, "target_step_id": leaf, "wire_id": "wire"}]


def test_shared_execution_and_path_cancellation(database):
    """同一输入交给两条路径，取消其中一条只结束它自己的步骤。"""
    with database.transaction() as c:
        first = begin(c)
        second = begin(c, "other")
        resident(c, first)
        resident(c, second)
        paths.cancel(c, first, at=AT)
        assert paths.read(c, first)["steps"][0]["status"] == "cancelled"
        assert paths.work_in(c, first) is None
        assert paths.read(c, second)["status"] == "active"


def test_empty_trigger_and_effect_failure_are_terminal(database):
    """失败事项与终态同时保存，重复收尾不会重复新增通知。"""
    with database.transaction() as c:
        path = begin(c)
        work = paths.work_in(c, path)
        work.update(dispatch_done=True, status="failed", result={"error": "dispatch failed"}, finished_at=AT)
        assert paths.save_work_in(c, path, work) == "failed"
        work = paths.work_in(c, path)
        assert len(work["outbox"]) == 1
        paths.save_work_in(c, path, work)
        assert len(paths.work_in(c, path)["outbox"]) == 1
        work["outbox"].clear()
        paths.save_work_in(c, path, work)
        assert paths.work_in(c, path) is None
        assert paths.read(c, path)["result"]["error"] == "dispatch failed"


def test_resident_handoff_does_not_duplicate_execution_result(database):
    """步骤只写图结果，终态后的输入变更不能重开步骤。"""
    with database.transaction() as c:
        path = begin(c)
        step = resident(c, path)
        with pytest.raises(ValueError, match="Agent execution history"):
            paths.transition_step(c, step, status="completed", at=AT, result={"reply": "copy"})
        paths.transition_step(c, step, status="completed", at=AT)
        with pytest.raises(ValueError, match="reopened"):
            paths.transition_step(c, step, status="running", at=AT)


def test_legacy_occurrence_and_conflicting_step_hash(database, monkeypatch):
    with database.transaction() as c:
        path = begin(c)
        assert len(path.split("_")[-1]) == 32
        old = path[:-20]
        c.execute("DELETE FROM trigger_path_work WHERE trigger_path_id=%s", (path,))
        c.execute("UPDATE trigger_paths SET trigger_path_id=%s,status='completed',finished_at=%s WHERE trigger_path_id=%s",
                  (old, AT, path))
        assert begin(c) == old
        assert len(paths.step_id(old, "effect", "node", "activation").split("_")[-1]) == 12
        another = begin(c, "another")
        step = resident(c, another)
        monkeypatch.setattr(paths, "step_id", lambda *args: step)
        with pytest.raises(ValueError, match="Conflicting"):
            resident(c, another, "other-node")


def test_cancel_records_delivery_still_in_queue(database):
    with database.transaction() as connection:
        path = begin(connection)
        key = paths.step_id(path, "operator", "wire-one", "5")
        work = paths.work_in(connection, path)
        work["dispatch_done"] = True
        work["deliveries"][key] = dict(step_id=key, wire_id="wire-one", cursor=5, queued_at=AT)
        paths.save_work_in(connection, path, work)
        paths.cancel(connection, path, at=AT)
        cancelled = paths.read(connection, path)
        assert paths.work_in(connection, path) is None
        assert cancelled["steps"][0]["status"] == "cancelled"
        assert cancelled["steps"][0]["wire_id"] == "wire-one"


def test_resident_outbox_follows_commit_and_keeps_first_event(database, monkeypatch):
    from management_portal.society_service.lineage import path_notifications
    delivered = []
    monkeypatch.setattr(path_notifications, "deliver", lambda lineage, path, item: delivered.append(item))
    monkeypatch.setattr(paths.failure_notification_port, "drain_path", path_notifications.drain_path)

    def finished(connection, lineage_id, path_id, steps, at):
        assert lineage_id == "lineage-one"
        assert all(s["kind"] == "resident" for s in steps)
        return {"all_finished:source": {"kind": "all_finished", "occurred_at": at}}

    monkeypatch.setattr(paths.failure_notification_port, "finished_items_in", finished)
    with database.transaction() as connection:
        path = begin(connection)
        leaf = resident(connection, path)
        other = resident(connection, path, "another")
    with pytest.raises(RuntimeError, match="rollback"):
        with database.transaction() as connection:
            paths.transition_step(connection, leaf, status="completed", at=AT)
            raise RuntimeError("rollback")
    assert not delivered
    with database.transaction() as connection:
        paths.transition_step(connection, leaf, status="completed", at=AT)
        assert paths.work_in(connection, path)["outbox"]["all_finished:source"]["occurred_at"] == AT
        assert not delivered
    assert delivered == [{"kind": "all_finished", "occurred_at": AT}]
    with database.transaction() as connection:
        work = paths.work_in(connection, path)
        assert not work["outbox"]
        work.update(dispatch_done=True)
        paths.save_work_in(connection, path, work)
        paths.transition_step(connection, other, status="failed", at=AT)
    assert delivered[-1] == {"kind": "failed_path"}
    assert len(delivered) == 2
    with database.transaction() as connection:
        assert paths.work_in(connection, path) is None


def test_failed_notification_recovered_from_committed_work(database, monkeypatch):
    from management_portal.society_service.lineage import path_notifications
    path = database.write(begin)
    with database.transaction() as connection:
        work = paths.work_in(connection, path)
        work.update(dispatch_done=True, status="failed", finished_at=AT)
        paths.save_work_in(connection, path, work)
    delivered = []
    monkeypatch.setattr(path_notifications, "deliver", lambda lineage, path, item: delivered.append(item))
    path_notifications.drain_lineage("lineage-one")
    path_notifications.drain_lineage("lineage-one")
    assert delivered == [{"kind": "failed_path"}]
    with database.transaction() as connection:
        assert paths.work_in(connection, path) is None
