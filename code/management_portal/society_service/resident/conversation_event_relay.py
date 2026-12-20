from __future__ import annotations

from management_common.database.time import iso_time
from management_common.location_records import located_record
from management_common.postgres_notifications import run_subscription, schema_payloads
from management_common.clock import utc_now_iso
from management_common.state import changes
from management_common.state.notifications import generations

import queue
import logging
import threading
import time
from typing import Any

from management_portal.notifications import notification_subject

from ..family import facade as family_facade
from . import conversation_stream as resident_conversation_stream
from ..input_progress import event_input_ids
from .conversation_records import LIVE_CHANNEL, RESIDENT_CONVERSATION_SCHEMA, conversation_event_notification, live_activity_event
from ..state_store import LineageDataStore
from . import conversation_records as resident_conversation_records, conversation_tail


LOGGER = logging.getLogger(__name__)
# Remembered business_refs of Resident messages (they never change once stored).
BUSINESS_REF_CACHE_LIMIT = 4096
DURABLE_RESCAN_SECONDS = 60.0



class ResidentConversationEventRelay:
    """Project the durable Conversation event log onto one instance-local bus.

    Dev and Release intentionally use separate notification buses while their
    workers share the canonical Conversation database. Every SocietyService
    therefore tails that database independently. Conversation writers only
    commit durable events; this relay is the sole realtime publication owner.
    Activity is not in the event log: its writers notify ``LIVE_CHANNEL`` and
    the relay publishes the Resident's current activity list.
    """

    def __init__(
        self,
        state_store: LineageDataStore,
        publisher: object,
        *,
        poll_seconds: float = 5.0,
        batch_size: int = 500,
    ) -> None:
        self._state_store = state_store
        self._publisher = publisher
        self._poll_seconds = max(0.01, float(poll_seconds))
        self._batch_size = max(1, min(int(batch_size), 2000))
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._live_thread: threading.Thread | None = None
        self._live_published_count = 0
        self._sequence = 0
        self._published_count = 0
        self._last_error = ""
        self._started_at = ""
        self._business_refs: dict[tuple[str, str], str] = {}
        self._cursors = {}
        self._callbacks = queue.Queue(maxsize=4096)
        self._callback_thread = None

    def _latest_sequence(self) -> int:
        # Both the head and resident cursors must describe the same committed instant.
        with self._state_store.database.readonly_snapshot() as connection:
            head = changes.page(connection, "conversation", self._state_store.database.schema).head
            self._cursors = {r["resident_id"]: int(r["cursor"]) for r in
                             connection.execute("SELECT resident_id,cursor FROM conversation_states")}
        return head

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            # Existing events are represented by the Snapshot sent when SSE
            # connects. Start at the committed tail and relay only new events.
            self._clock = generations(self._state_store.database.dsn)
            self._sequence = self._latest_sequence()
            self._last_error = ""
            self._started_at = utc_now_iso()
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run,
                name="lineage-resident-conversation-event-relay",
                daemon=True,
            )
            self._callback_thread = threading.Thread(target=self._run_callbacks, name="conversation-projections",
                                                     daemon=True)
            self._callback_thread.start()
            self._thread.start()
            self._live_thread = threading.Thread(
                target=self._run_live,
                name="lineage-resident-conversation-live-relay",
                daemon=True,
            )
            self._live_thread.start()

    def stop(self, timeout: float = 6.0) -> None:
        self._stop.set()
        for thread in (self._thread, self._live_thread, self._callback_thread):
            if thread is not None:
                thread.join(timeout=max(0.0, float(timeout)))

    def _live_events(self, resident_ids: set[str]) -> list[dict[str, Any]]:
        with self._state_store.database.read() as connection:
            rows = connection.execute(
                'SELECT resident_id, cursor, activity_json FROM conversation_states WHERE resident_id = ANY(%s)',
                (sorted(resident_ids),),
            ).fetchall()
        return [
            live_activity_event(
                str(row["resident_id"]),
                int(row["cursor"] or 0),
                located_record(row["activity_json"] or []),
            )
            for row in rows
        ]

    def _run_live(self) -> None:
        database = self._state_store.database

        def publish_changes(connection):
            while not self._stop.is_set():
                changed = set(schema_payloads(connection, database.schema, timeout=1.0, burst_seconds=0.02))
                if changed:
                    for event in self._live_events(changed):
                        self._publish(event)
                        with self._lock:
                            self._live_published_count += 1

        def retry(exc):
            with self._lock:
                self._last_error = f"{exc.__class__.__name__}: {exc}"[:1000]
            LOGGER.exception("Resident Conversation live relay failed")
            self._stop.wait(1.0)

        run_subscription(
            database.dsn, LIVE_CHANNEL, publish_changes, stopped=self._stop.is_set,
            retry_errors=Exception, on_error=retry,
        )

    def _events_after(self, sequence: int) -> list[tuple[int, dict[str, Any]]]:
        batch = []
        with self._state_store.database.read() as connection:
            page = changes.page(connection, "conversation", self._state_store.database.schema, after=sequence, limit=self._batch_size)
            pending = page.items
            if page.reset:
                # The relay may outlive an expired removal. Reconstruct pending
                # residents from their durable heads, keeping each delivered cursor.
                heads = connection.execute("SELECT resident_id,cursor FROM conversation_states "
                                           "ORDER BY resident_id").fetchall()
                changed = [row["resident_id"] for row in heads
                           if int(row["cursor"]) > self._cursors.get(row["resident_id"], 0)]
                pending = [(resident_id, True, page.head if idx + 1 == len(changed) else sequence)
                           for idx, resident_id in enumerate(changed)]
                if not pending:
                    self._sequence = page.head
            for resident_id, _, revision in pending:
                remaining = self._batch_size - len(batch)
                rows = connection.execute(
                    "SELECT resident_id,cursor,event_type,occurred_at,payload_json FROM conversation_events "
                    "WHERE resident_id=%s AND cursor>%s ORDER BY cursor LIMIT %s",
                    (resident_id, self._cursors.get(resident_id, 0), remaining + 1),
                ).fetchall()
                for row in rows[:remaining]:
                    batch.append((sequence, self._event(row)))
                if len(rows) <= remaining:
                    sequence = revision
                    if batch:
                        batch[-1] = (sequence, batch[-1][1])
                    else:
                        self._sequence = sequence
                if len(batch) == self._batch_size:
                    break
        if not batch:
            return []
        events = resident_conversation_stream.get_repository().hydrate_events([event for _, event in batch])
        return [(rev, event) for (rev, _), event in zip(batch, events)]

    def _remember(self, sequence: int, event: dict[str, Any]) -> None:
        self._sequence = sequence
        self._cursors[event["resident_id"]] = int(event["cursor"])

    @staticmethod
    def _event(row: Any) -> dict[str, Any]:
        return {
            "schema": RESIDENT_CONVERSATION_SCHEMA,
            "event_type": str(row["event_type"]),
            "resident_id": str(row["resident_id"]),
            "cursor": int(row["cursor"]),
            "occurred_at": iso_time(row["occurred_at"]),
            "payload": located_record(row["payload_json"]),
        }

    def _publish(self, event: dict[str, Any]) -> None:
        resident_id = str(event["resident_id"])
        # Family rows do not subscribe to each member's conversation. Signal
        # the committed settings change without broadcasting its contents.
        if event["event_type"] == resident_conversation_records.RUNTIME_SETTINGS_CHANGED:
            self._publisher.publish(
                notification_subject("resident", resident_id, scope="runtime_settings"),
                {"kind": "changed"},
            )
        self._publisher.publish(
            notification_subject("resident", resident_id, scope="conversation"),
            {
                "kind": "conversation_event",
                "event": conversation_event_notification(event),
            },
        )
        while not self._stop.is_set():
            try:
                self._callbacks.put(event, timeout=0.2)
                break
            except queue.Full:
                continue

    def _run_callbacks(self):
        while not self._stop.is_set():
            try:
                event = self._callbacks.get(timeout=0.5)
            except queue.Empty:
                continue
            for publish in (self._publish_facade_projections, self._publish_chatroom_progress):
                try:
                    publish(event)
                except Exception:
                    LOGGER.exception("Conversation projection callback failed")

    def _publish_chatroom_progress(self, event: dict[str, Any]) -> None:
        # A Chatroom shows the progress of each Resident it called
        # (decision_a6bebf4ac283); its view reloads when such an input moves
        # in the queue or the Resident's live work on it changes.  Features
        # declare the inputs they deliver (portal_features ``resident.inputs``).
        resident_id = str(event.get("resident_id") or "")
        try:
            from management_common import feature_contributions

            inputs = dict.fromkeys((resident_id, message_id) for message_id in event_input_ids(event))
            for source_id, message_id in list(inputs):
                if family_facade.parse_relay_mark(self._business_ref(source_id, message_id)):
                    inputs.update(dict.fromkeys(family_facade.relay_sources_of(source_id, message_id)))
            for source_id, message_id in inputs:
                business_ref = self._business_ref(source_id, message_id)
                for _feature, delivered in feature_contributions.contributions("resident.inputs"):
                    if not business_ref.startswith(delivered.BUSINESS_REF_PREFIX):
                        continue
                    delivered.handle_resident_progress(
                        business_ref=business_ref, resident_id=source_id, message_id=message_id,
                    )
                    if event.get("event_type") == resident_conversation_records.INPUT_STATE_CHANGED:
                        # Members carry a Family relay ref, not the Chatroom ref.
                        # Reconcile the original call even with no browser open;
                        # GetInputState decides whether routing or work finished.
                        delivered.handle_resident_terminal(
                            business_ref=business_ref, resident_id=source_id, message_id=message_id,
                        )
        except Exception:
            LOGGER.exception("Chatroom progress notification failed")

    def _business_ref(self, resident_id: str, message_id: str) -> str:
        # A stored message's business_ref never changes, so each is read once.
        key = (resident_id, message_id)
        with self._lock:
            if key in self._business_refs:
                return self._business_refs[key]
        repository = resident_conversation_stream.get_repository()
        business_ref = str(repository.message_business_ref(resident_id, message_id) or "")
        if business_ref or repository.message(resident_id, message_id) is not None:
            with self._lock:
                if len(self._business_refs) >= BUSINESS_REF_CACHE_LIMIT:
                    self._business_refs.pop(next(iter(self._business_refs)))
                self._business_refs[key] = business_ref
        return business_ref

    def _publish_facade_projections(self, event: dict[str, Any]) -> None:
        # A Family facade's Conversation shows its members' replies
        # (decision_44cf587c1721); its viewers reload when a relayed member
        # message changes.
        try:
            facades = family_facade.projection_targets(event)
        except Exception:
            LOGGER.exception("Family facade projection lookup failed")
            return
        for facade_id in facades:
            self._publisher.publish(
                notification_subject("resident", facade_id, scope="projection"),
                {
                    "kind": "facade_projection",
                    "member_resident_id": str(event["resident_id"]),
                    "cursor": int(event.get("cursor") or 0),
                },
            )

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                # A healthy listener can miss an object hint; bound the wait from this read.
                rescan_at = time.monotonic() + DURABLE_RESCAN_SECONDS
                token = self._clock.snapshot(changes.schema() + ":stream:conversation")
                events = self._events_after(self._sequence)
                conversation_tail.relay_scanned()
                if not events:
                    if token is None:
                        self._stop.wait(max(3.0, self._poll_seconds))
                    else:
                        # Short waits make stop() responsive without polling PostgreSQL.
                        while not self._stop.is_set() and self._clock.current(token):
                            remaining = rescan_at - time.monotonic()
                            if remaining <= 0:
                                break
                            self._clock.wait(token, timeout=min(1.0, remaining))
                    continue
                for sequence, event in events:
                    if self._stop.is_set():
                        break
                    conversation_tail.publish(event)
                    self._publish(event)
                    with self._lock:
                        self._remember(sequence, event)
                        self._published_count += 1
                        self._last_error = ""
            except Exception as exc:
                with self._lock:
                    self._last_error = f"{exc.__class__.__name__}: {exc}"[:1000]
                LOGGER.exception("Resident Conversation event relay failed")
                self._stop.wait(max(0.5, self._poll_seconds))

    def health(self) -> dict[str, Any]:
        thread = self._thread
        with self._lock:
            return {
                "running": bool(thread is not None and thread.is_alive()),
                "sequence": self._sequence,
                "published_count": self._published_count,
                "live_running": bool(
                    self._live_thread is not None and self._live_thread.is_alive()
                ),
                "live_published_count": self._live_published_count,
                "last_error": self._last_error,
                "started_at": self._started_at,
            }
