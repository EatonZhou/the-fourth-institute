"""Committed task hints on the authenticated change feed.

:module: platform.core
"""
from queue import Empty, Queue
from types import SimpleNamespace

import pytest

from management_common.tasks import store
from management_portal import permission_system, resources
from management_portal.notifications import task_changes
from management_portal.notifications.bus import NotificationHub
from management_portal.runtime.portal_changes import ChangeSubscription
from management_portal.web.web_read_caches import _portal_change_payload


def test_task_listener_reopens_after_local_transport_failure(monkeypatch):
    from contextlib import contextmanager
    from threading import Event
    import json

    hub = NotificationHub()
    messages = Queue()
    hub.subscribe(messages.put)
    closed = []
    done = Event()

    @contextmanager
    def listen(*args, **kwargs):
        connection = len(closed)
        try:
            yield connection
        finally:
            closed.append(connection)

    def payloads(connection, schema, **kwargs):
        if connection == 0:
            raise OSError("local notification socket closed")
        if not done.is_set():
            done.set()
            yield task_changes.TASK_CHANGES.domain + ":" + json.dumps(["test-task", "job"])
        else:
            import time
            time.sleep(.01)

    monkeypatch.setattr(task_changes, "get_notification_hub", lambda: hub)
    monkeypatch.setattr(task_changes, "listen", listen)
    monkeypatch.setattr(task_changes, "schema_payloads", payloads)
    close = task_changes.start_task_listener()
    try:
        assert [messages.get(timeout=4).subject for _ in range(2)] == ["portal.gateway.reconnected"] * 2
        assert messages.get(timeout=2).payload == {"kind": "test-task", "task_id": "job"}
    finally:
        close()
    assert closed == [0, 1]


def test_conversation_permission_check_only_receives_visible_resident_ids(monkeypatch):
    hub = NotificationHub()
    visible = "resident_aaaaaaaaaaaa"
    hidden = "resident_bbbbbbbbbbbb"
    checked = []

    def readable(instruction, key, ids, *, actor):
        checked.append((instruction, set(ids)))
        if instruction == "GetResident":
            return {visible}
        raise OSError("permission lookup interrupted")

    monkeypatch.setattr(permission_system, "readable_ids", readable)
    notifications = [
        hub.publish(f"portal.resident.changed.{rid}.conversation",
                    {"kind": "conversation_event", "event": {"resident_id": rid, "text": "private"}})
        for rid in (hidden, visible, visible)
    ]
    payload = _portal_change_payload("reader", notifications, {"resident"})
    assert checked == [("GetResident", {visible, hidden}), ("GetConversation", {visible})]
    assert payload["snapshot_required"] and not payload["resident_events"]
    assert payload["changed"] == {"resident": [visible]}


def test_committed_change_uses_current_visibility(monkeypatch):
    hub = NotificationHub()
    messages = Queue()
    hub.subscribe(messages.put)
    monkeypatch.setattr(task_changes, "get_notification_hub", lambda: hub)
    close = task_changes.start_task_listener()
    try:
        assert messages.get(timeout=5).subject == "portal.gateway.reconnected"
        with pytest.raises(ValueError), store.database().transaction() as conn:
            store.enqueue(conn, kind="wall-job", task_id="rollback", payload={})
            raise ValueError("rollback")
        with store.database().transaction() as conn:
            store.enqueue(conn, kind="wall-job", task_id="job", subject="project", actor="author",
                          payload={"private": "private inputs"})
            with pytest.raises(Empty):
                messages.get(timeout=.1)
        message = messages.get(timeout=5)
        assert message.payload == {"kind": "wall-job", "task_id": "job"}
        subscription = ChangeSubscription({"task"}, set())
        assert subscription.accepts(message)
        assert not ChangeSubscription({"resource"}, set()).accepts(message)
        monkeypatch.setattr(permission_system, "permitted_ids",
                            lambda actor, *args: {"project"} if actor == "reader" else set())
        service = SimpleNamespace(references=lambda ids, actor: {
            "items": [{"status": "available", "reference": {"exists": True}} for _ in ids]})
        monkeypatch.setattr(resources, "get_resource_service", lambda: service)
        for actor in ("author", "reader", "unrelated"):
            result = _portal_change_payload(actor, [message, message], subscription.domains)
            if actor == "unrelated":
                assert result["domains"] == [] and "task_changes" not in result
            else:
                assert result["task_changes"] == [{"kind": "wall-job", "task_id": "job", "subject": "project"}]
        with store.database().transaction() as conn:
            conn.execute("UPDATE tasks SET progress=%s::jsonb WHERE task_id='job'", ('{"private":"step"}',))
        assert messages.get(timeout=5).payload == message.payload
    finally:
        close()
