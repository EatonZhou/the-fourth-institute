"""Committed Home source events, cache visibility and ready notifications."""
import subprocess
import sys
import threading
from queue import Empty, Queue

import psycopg
import pytest

from management_common.portal.database import _database_schema
from management_portal.notifications import bus
from management_portal.web import home_changes, web_read_caches
from tests.support.feature_storage_installation_support import configured, runtime  # noqa: F401


def test_home_commits(configured, monkeypatch):
    from management_portal.execution.schema import install_execution_schema
    from management_portal.society_service.state_store import LineageDataStore
    from management_portal.society_service.workflow.scheduled_changes import notify_resident

    install_execution_schema()
    LineageDataStore().install()
    events = Queue()
    hub = bus.NotificationHub()
    hub.subscribe(events.put)
    monkeypatch.setattr(home_changes, "get_notification_hub", lambda: hub)
    stop = home_changes.start_home_listener()
    accounts = _database_schema("execution_accounts")
    society = _database_schema("society")
    try:
        assert events.get(timeout=6).subject == "portal.gateway.reconnected"
        with psycopg.connect(configured.database_url) as writer:
            insert = f"INSERT INTO {accounts}.login_states(account_id,state) VALUES ('sample','logged_out')"
            writer.execute(insert)
            with pytest.raises(Empty):
                events.get(timeout=.4)
            writer.rollback()
            writer.execute(insert)
            writer.commit()
            assert events.get(timeout=4).subject == "portal.projection.changed.home_status.accounts"
            scheduler = _database_schema("execution_runtime")
            writer.execute(f"INSERT INTO {scheduler}.capacity_settings(capacity_key,limit_value) VALUES ('sample',1)")
            writer.commit()
            assert {events.get(timeout=4).subject for _ in range(2)} == {
                "portal.projection.changed.account_quota.current", "portal.projection.changed.home_status.accounts"}
            subprocess.run([sys.executable, "-c",
                            "import psycopg, sys; c = psycopg.connect(sys.stdin.readline().strip()); "
                            "c.execute(sys.stdin.readline()); c.commit()"],
                           input=(configured.database_url + "\n" +
                                  f"INSERT INTO {society}.lineages(lineage_id) VALUES ('lineage_123456789abc')"),
                           text=True, check=True, timeout=5)
            event = events.get(timeout=4)
            assert (event.subject, event.payload) == (
                "portal.projection.changed.home_status.scheduled",
                {"lineage_id": "lineage_123456789abc", "source_read": "GetLineage", "fields": ["schedule"]})
            writer.execute(f"SET search_path TO {society}")
            writer.execute("INSERT INTO lineage_nodes(node_id,lineage_id,node_type) VALUES "
                           "('source', 'lineage_123456789abc', 'event_source'),"
                           "('resident_fixture', 'lineage_123456789abc', 'resident')")
            writer.execute("INSERT INTO lineage_components(node_id,config_json) VALUES ('source',"
                           "jsonb_build_object('event_type','time.reached'))")
            writer.execute("INSERT INTO lineage_edges(edge_id,lineage_id,edge_type,source_node_id,target_node_id)"
                           " VALUES ('edge', 'lineage_123456789abc','route','source','resident_fixture')")
            notify_resident(writer, "resident_fixture")
            writer.commit()
            event = events.get(timeout=4)
            assert event.payload == {"fields": ["schedule"], "lineage_id": "lineage_123456789abc",
                                     "resident_id": "resident_fixture", "source_read": "GetLineage"}
            cache = web_read_caches._SCHEDULED_TRIGGERED_READ_CACHE
            assert cache.get("fixture", lambda: "before disconnect") == "before disconnect"
            # The listener and this writer are on the fixture's private cluster.
            assert writer.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                                  "WHERE application_name='portal-state-listener'").fetchone()[0]
            writer.execute(f"UPDATE {accounts}.login_states SET state='logged_in' WHERE account_id='sample'")
            writer.commit()
            assert events.get(timeout=8).subject == "portal.gateway.reconnected"
            assert cache.get("fixture", lambda: "after reconnect") == "after reconnect"
            assert writer.execute(f"SELECT state FROM {accounts}.login_states WHERE account_id='sample'").fetchone()[0] == "logged_in"
    finally:
        stop()


def test_ready_after_cache_install(monkeypatch):
    monkeypatch.setattr(bus, "nats_enabled", lambda: False)
    cache = web_read_caches._SCHEDULED_TRIGGERED_READ_CACHE
    ready, release = threading.Event(), threading.Event()
    observed = []
    actor = "fixture-user"

    def observe(event):
        if event.subject.endswith("home_status.scheduled") and event.payload.get("actor") == actor:
            observed.append(cache.get(actor, lambda: pytest.fail("ready before installation")))
            ready.set()

    unsub = bus.get_notification_hub().subscribe(observe)
    try:
        def build():
            assert release.wait(3)
            return {"loaded": True}
        assert cache.get(actor, build, cold_value={"loaded": False}) == {"loaded": False}
        release.set()
        assert ready.wait(3)
        assert observed == [{"loaded": True}]
    finally:
        release.set()
        unsub()
        cache.discard(lambda key: key == actor)

def test_monitor_completes_sample_before_waking_reader(configured, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from management_portal.execution.accounts.monitor import AccountMonitor

    from management_portal.execution.schema import install_execution_schema
    install_execution_schema()
    account = SimpleNamespace(account_id="fixture", provider="provider_api", kind="api_profile",
                              billing_account_id="", quota_enabled=False)
    accounts = MagicMock()
    accounts.accounts.return_value = (account,)
    accounts.observe.return_value = {"status": "ok", "rate_limits": [{"remaining_percent": 45}]}
    accounts.runtime_catalog.return_value = {}
    observations = MagicMock()
    observations.state.return_value = {}
    monitor = AccountMonitor(accounts, MagicMock(), usage_store=MagicMock(), login_state_store=MagicMock(),
                             observation_store=observations)
    monkeypatch.setattr(bus, "nats_enabled", lambda: False)
    events = Queue()
    def receive(event):
        if event.payload.get("fields") == ["sample"]:
            events.put((event.subject, monitor._samples["fixture"]["rate_limits"][0]["remaining_percent"]))
    unsub = bus.get_notification_hub().subscribe(receive)
    try:
        monitor.start()
        assert events.get(timeout=5) == ("portal.projection.changed.account_quota.current", 45)
        assert events.get(timeout=5) == ("portal.projection.changed.home_status.accounts", 45)
        observations.append.assert_called_once()
    finally:
        monitor.close()
        unsub()


def test_committed_schedule_from_resident_writers(configured, monkeypatch):
    from management_common.portal.database import portal_database
    from management_portal.society_service.resident import execution_storage, storage

    db = portal_database(schema="society")
    rid = "resident_123456789abc"
    lid = "lineage_123456789abc"
    with db.install_schema() as conn:
        from management_common.state import changes
        changes.install(conn)
        conn.execute("CREATE TABLE residents(resident_id text PRIMARY KEY, title text)")
        execution_storage.create_schema(conn)
        conn.execute("CREATE TABLE lineage_components(node_id text PRIMARY KEY, config_json jsonb)")
        conn.execute("CREATE TABLE lineage_edges(lineage_id text, source_node_id text, target_node_id text, "
                     "edge_type text, target_port text)")
        conn.execute("""INSERT INTO lineage_components VALUES ('clock','{"event_type":"time.reached"}')""")
        conn.execute("INSERT INTO lineage_edges VALUES (%s,'clock',%s,'route','invoke')", (lid, rid))
    events = Queue()
    hub = bus.NotificationHub()
    hub.subscribe(events.put)
    monkeypatch.setattr(home_changes, "get_notification_hub", lambda: hub)
    stop = home_changes.start_home_listener()
    try:
        assert events.get(timeout=6).subject == "portal.gateway.reconnected"
        for write in (
            lambda c: storage.put_fields(c, "residents", {"title": ("title", "text")}, rid, {"title": "clock"}),
            lambda c: execution_storage.put(c, rid, 1, {"execution_id": "execution_sample"}),
        ):
            with db.transaction() as conn:
                write(conn)
                with pytest.raises(Empty):
                    events.get(timeout=.1)
            event = events.get(timeout=4)
            assert event.subject == "portal.projection.changed.home_status.scheduled"
            assert event.payload == {"fields": ["schedule"], "lineage_id": lid,
                                     "resident_id": rid, "source_read": "GetLineage"}
    finally:
        stop()
