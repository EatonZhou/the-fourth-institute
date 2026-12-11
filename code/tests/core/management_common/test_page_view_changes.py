"""Page invalidations follow committed source data and resume from a stream head."""
from unittest.mock import Mock

import pytest

from management_common.portal.database import portal_database
from management_common.state import changes
from management_portal.notifications import view_changes
from scripts.install_subagent_steps_source import install
from tests.support.feature_storage_installation_support import configured, runtime


def test_subagent_commit_and_home_actor(configured):
    agent = portal_database(schema="agent")
    with agent.install_schema() as conn:
        changes.install(conn)
        conn.execute("CREATE TABLE sequences(sequence_key bigint primary key, updated_at timestamptz, chat_revision bigint)")
        conn.execute("CREATE TABLE agents(trace_sequence_key bigint unique, agent_id text, sequence_kind text)")
        conn.execute("INSERT INTO sequences VALUES (1,now(),0),(2,now(),0)")
        conn.execute("INSERT INTO agents VALUES (1,'resident_a/trace','subagent_trace'),(2,'resident_b','agent_trace')")
    install()
    install()
    cursors = view_changes.heads()
    hub = Mock()
    with pytest.raises(ValueError):
        with agent.transaction() as conn:
            conn.execute("UPDATE sequences SET chat_revision=1")
            raise ValueError("rollback")
    view_changes.deliver("subagent-steps", cursors, hub)
    hub.publish.assert_not_called()
    with agent.transaction() as conn:
        conn.execute("UPDATE sequences SET chat_revision=2")
    view_changes.deliver("subagent-steps", cursors, hub)
    hub.publish.assert_called_once_with("portal.projection.changed.subagent-steps.resident_a", {"fields": ["ready"]})
    view_changes.record("agent-usage", "viewer")
    view_changes.deliver("agent-usage", cursors, hub)
    hub.publish.assert_called_with("portal.projection.changed.home_status.usage", {"actor": "viewer", "fields": ["ready"]})


def test_status_file_atomic_replace_invalidates_its_resident(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from management_portal.society_service.resident import watchboard_changes

    status = tmp_path / "status.json"
    status.write_text("{}")
    registering, allow_install, updated = Event(), Event(), Event()
    observed = []

    def capture(stream, key):
        observed.append((stream, key))
        updated.set()

    add = watchboard_changes.RecursiveFileChangeWatcher.add_directories

    def paused_add(watcher, directories):
        registering.set()
        assert allow_install.wait(5)
        return add(watcher, directories)

    owners = {}
    monkeypatch.setattr(watchboard_changes, "_by_pid", owners)
    monkeypatch.setattr(watchboard_changes, "record", capture)
    monkeypatch.setattr(watchboard_changes.RecursiveFileChangeWatcher, "add_directories", paused_add)
    with ThreadPoolExecutor() as pool:
        try:
            pool.submit(watchboard_changes.observe, "resident_a", status).result(timeout=2)
            assert registering.wait(2)
            pool.submit(watchboard_changes.observe, "resident_a", status).result(timeout=1)
            # A change in the registration gap and a subsequent inotify change
            # must both invalidate the first reader's status.
            status.write_text('{"state":"running"}')
            allow_install.set()
            assert updated.wait(3)
            updated.clear()
            replacement = tmp_path / "next"
            replacement.write_text('{"state":"done"}')
            replacement.replace(status)
            assert updated.wait(3)
            assert set(observed) == {("watchboard", "resident_a")}
        finally:
            allow_install.set()
            for owner in owners.values():
                owner.requests.put(None)
