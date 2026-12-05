"""Reconcile a durable Conversation across missed hints and PostgreSQL listener loss."""
from collections import defaultdict
from contextlib import contextmanager
import threading
import time
from types import SimpleNamespace

import psycopg
from psycopg.rows import dict_row

from management_common.state import changes, notifications
from management_portal.society_service.resident import conversation_event_relay as pump
from tests.core.management_common.postgres_test_database import start_disposable_cluster


def until(predicate, *, timeout=8):
    end = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < end, "timed out waiting for relay state"
        time.sleep(.01)


def test_shared_listener_delivers_live_resident_activity(monkeypatch):
    dsn = start_disposable_cluster()
    db = SimpleNamespace(dsn=dsn, schema="society")
    relay = pump.ResidentConversationEventRelay(SimpleNamespace(database=db), None)
    received = set()

    def live_events(resident_ids):
        received.update(resident_ids)
        relay._stop.set()
        return []

    monkeypatch.setattr(relay, "_live_events", live_events)
    thread = threading.Thread(target=relay._run_live, daemon=True)
    thread.start()
    try:
        with psycopg.connect(dsn, autocommit=True) as writer:
            deadline = time.monotonic() + 5
            while not relay._stop.is_set() and time.monotonic() < deadline:
                writer.execute("SELECT pg_notify(%s, %s)", (pump.LIVE_CHANNEL, "society:resident_fixture"))
                relay._stop.wait(0.1)
        assert received == {"resident_fixture"}
    finally:
        relay._stop.set()
        thread.join(3)
    assert not thread.is_alive()


def test_rescan_missed_notification_then_drain_through_listener_reconnect(monkeypatch):
    # A private server lets this test disconnect precisely the listener under test.
    dsn = start_disposable_cluster()
    monkeypatch.setattr(changes, "schema", lambda: "portal_changes")
    with psycopg.connect(dsn) as writer:
        changes.install(writer)
        writer.execute("CREATE TABLE conversation_states(resident_id text primary key,cursor bigint not null)")
        writer.execute("""CREATE TABLE conversation_events(resident_id text,cursor bigint,event_type text,
                       occurred_at timestamptz default now(),payload_json jsonb default '{}',
                       primary key(resident_id,cursor))""")
        source = next(rule for rule in changes.STATE.stream_sources if rule.table == "society.conversation_events")
        for ddl in changes.source_ddl("public", source):
            writer.execute(ddl)

    def append(*residents):
        with psycopg.connect(dsn) as writer:
            for resident in residents:
                writer.execute("""WITH head AS (INSERT INTO conversation_states VALUES(%s,1)
                    ON CONFLICT(resident_id) DO UPDATE SET cursor=conversation_states.cursor+1
                    RETURNING resident_id,cursor)
                    INSERT INTO conversation_events(resident_id,cursor,event_type)
                    SELECT resident_id,cursor,'resident.message.appended' FROM head""", (resident,))

    @contextmanager
    def snapshot():
        with psycopg.connect(dsn, row_factory=dict_row) as reader:
            reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            yield reader

    db = SimpleNamespace(schema="public", dsn=dsn, read=snapshot, readonly_snapshot=snapshot)
    # Hold a second listener session before LISTEN to make the reconnect race deterministic.
    reconnecting, resume = threading.Event(), threading.Event()
    pids = []
    session = notifications._Listener._session

    def enter_session(listener, conn):
        pids.append(conn.info.backend_pid)
        if len(pids) == 2:
            reconnecting.set()
            assert resume.wait(20)
        session(listener, conn)

    monkeypatch.setattr(notifications._Listener, "_session", enter_session)
    interval = 1.5
    assert pump.DURABLE_RESCAN_SECONDS == 60
    monkeypatch.setattr(pump, "DURABLE_RESCAN_SECONDS", interval)
    # Keep the clock's token valid beyond the reconciliation interval.
    monkeypatch.setattr(notifications, "RECONCILE_SECONDS", 180)
    a, b = "resident_aaaaaaaaaaaa", "resident_bbbbbbbbbbbb"
    append(a)
    listener = notifications._Listener(dsn)
    clock = listener.clock
    monkeypatch.setattr(pump, "generations", lambda dsn: clock)
    dropped = threading.Event()
    receive = clock._receive

    def drop_once(payload):
        if payload == "portal_changes:stream:conversation" and not dropped.is_set():
            dropped.set()
        else:
            receive(payload)

    monkeypatch.setattr(clock, "_receive", drop_once)
    waiting = threading.Event()
    wait = clock.wait

    def healthy_wait(token, timeout):
        waiting.set()
        return wait(token, timeout)

    monkeypatch.setattr(clock, "wait", healthy_wait)
    sink, tail = [], []
    def event_key(event):
        return event["resident_id"], event["cursor"]
    publisher = SimpleNamespace(publish=lambda _, data: sink.append(event_key(data["event"])))
    relay = pump.ResidentConversationEventRelay(SimpleNamespace(database=db), publisher, batch_size=1)
    monkeypatch.setattr(relay, "_run_live", lambda: None)
    monkeypatch.setattr(relay, "_publish_facade_projections", lambda e: None)
    monkeypatch.setattr(relay, "_publish_chatroom_progress", lambda e: None)
    monkeypatch.setattr(pump.conversation_tail, "publish", lambda event: tail.append(event_key(event)))
    monkeypatch.setattr(pump.resident_conversation_stream, "get_repository",
                        lambda: SimpleNamespace(hydrate_events=lambda events: events))
    try:
        until(lambda: clock.available)
        relay.start()
        assert waiting.wait(5)
        token = clock.snapshot("portal_changes:stream:conversation")
        append(a)
        start = time.monotonic()
        assert dropped.wait(2)
        until(lambda: sink == [(a,2)], timeout=interval+1)
        elapsed = time.monotonic()-start
        assert clock.current(token), "the fallback must work even without generation or epoch changes"

        with psycopg.connect(dsn) as control:
            assert control.execute("SELECT pg_terminate_backend(%s)", (pids[0],)).fetchone()[0]
        assert reconnecting.wait(5)
        assert not clock.current(token) and not clock.available
        append(b,a,b)
        until(lambda: len(sink)==4)  # disconnect polling while the second LISTEN is held
        append(b,a)  # committed in the subscribe gap; no corresponding notification survives
        resume.set()
        until(lambda: clock.available)
        until(lambda: len(sink)==6)  # drain the gap before any post-reconnect writer wakes us
        append(a,b)
        until(lambda: len(sink)>=8)
        by_resident = defaultdict(list)
        for resident, cursor in sink:
            by_resident[resident].append(cursor)
        assert by_resident == {a:[2,3,4,5], b:[1,2,3,4]}
        assert tail == sink
        with snapshot() as c:
            head = changes.page(c, "conversation", "public").head
        until(lambda: relay.health()["sequence"] == head)
        print(f"healthy fallback {elapsed:.3f}s; per-resident cursors {dict(by_resident)}; stream head {head}")
    finally:
        resume.set()
        relay.stop()
        listener.stopping.set()
        listener.thread.join(5)
