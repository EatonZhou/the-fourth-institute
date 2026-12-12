"""Mailbox admission and legacy waiting inputs."""
import pytest

from management_portal.society_service import lifecycle
from management_portal.society_service.resident import execution_work as work, protocol, record_domain as records, conversation_stream as resident_conversation_stream
from tests.support.cross_owner_storage_test_support import ACTOR, owners  # noqa: F401
from tests.support.team_workflow_test_support import team  # noqa: F401
from tests.support.resident_queue_reorder_test_support import _queue


def test_legacy_hold_admits_first_waiting_item(team):
    rid, _ = _queue(team, 3)
    queue = _read(rid)["queue"]
    first = queue[0]["user_message_id"]
    queue[0]["mailbox_held"] = True
    job = {}
    assert work.advance_waiting(job, queue, "2026-12-12T04:00:00Z")
    assert job["user_message_id"] == first


def test_legacy_queue_flag_is_discarded_on_read_and_write(team):
    from management_portal.society_service.lineage.data_mailbox import mailbox_queues, sync_mailbox_queue
    from management_portal.society_service.state_store import get_lineage_data_store

    rid, _ = _queue(team, 3)
    with get_lineage_data_store().database.transaction() as connection:
        queue = mailbox_queues(connection, [rid])[rid]
        first = queue[0]["user_message_id"]
        connection.execute("""UPDATE resident_mailbox SET item_json=item_json || '{"mailbox_held":true}'::jsonb
                              WHERE resident_id=%s AND message_id=%s""", (rid, first))
        assert mailbox_queues(connection, [rid])[rid] == queue
        queue[0]["mailbox_held"] = True
        sync_mailbox_queue(connection, rid, queue)
        row = connection.execute("SELECT item_json FROM resident_mailbox WHERE resident_id=%s AND message_id=%s",
                                 (rid, first)).fetchone()
        assert "mailbox_held" not in row["item_json"]


def _read(resident_id):
    return work.read(records.find_resident(resident_id))


def _open_without_worker(team, monkeypatch):
    # Keep the real intake/admission and durable owner; only Worker wake is
    # suppressed so these tests cannot issue a Provider/model request.
    monkeypatch.setattr(lifecycle, "notify_execution_binding", lambda *a, **k: None)
    monkeypatch.setattr(lifecycle, "wake_execution_binding", lambda *a, **k: None)
    protocol.change_resident_state(team.target["resident_id"], ACTOR, state_domain="intake", transition="open")


def test_stale_queue_write_rolls_back_and_keeps_tail(team):
    rid, entries = _queue(team, 3)
    stale = _read(rid)
    stale["queue"].pop()
    with pytest.raises(ValueError, match="Unfinished Resident input"):
        work.write(records.find_resident(rid), stale)
    assert [i["user_message_id"] for i in _read(rid)["queue"]] == [e["user_message_id"] for e in entries[1:]]


def test_usage_rejection_retains_original_envelope_and_manual_close(team, monkeypatch):
    from management_portal.society_service import background_tasks as tasks
    from management_portal.society_service.resident import quota_rejection, execution_storage
    from management_portal.society_service.state_store import get_lineage_data_store

    _open_without_worker(team, monkeypatch)
    rid, _ = _queue(team, 2)
    record = records.find_resident(rid)
    before = _read(rid)
    with records.state_lock(rid):
        assert quota_rejection.defer(record, before, "2026-12-05T12:10:00Z")
    after = _read(rid)
    assert not after.get("execution_id")
    original = execution_storage.queue_input(before)
    assert after["queue"] == [{**original, "retry_of_execution_id": before["execution_id"]}, *before["queue"]]
    assert resident_conversation_stream.get_repository().input_state(rid, before["user_message_id"])["state"] == "queued"
    with get_lineage_data_store().database.read() as c:
        task = tasks.store.read_task(c, tasks.QUOTA_REJECTION, before["execution_id"])
    assert task["payload"]["message_id"] == before["user_message_id"]
    protocol.change_resident_state(rid, ACTOR, state_domain="intake", transition="close")
    assert quota_rejection.recover(task["task_id"], task["payload"]) is None
    assert not records.find_resident(rid)["intake_open"]
