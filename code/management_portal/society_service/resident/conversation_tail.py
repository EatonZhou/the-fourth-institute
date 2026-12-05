"""Share the relay's most recent durable events among current watchers of a Resident."""
from __future__ import annotations

import copy
import threading
import time
import weakref
from collections import deque

from management_common.service.shutdown import shutdown_requested
from .conversation_records import compact_json, MAX_INLINE_NOTIFICATION_BYTES, RUNTIME_SETTINGS_CHANGED


class ConversationTail:
    def __init__(self):
        self.condition = threading.Condition()
        self.events = deque(maxlen=64)
        self.watermark = 0
        self.identity_revision = 0
        self.verified_at = 0.0
        self.durable_cursor = 0

    def invalidate(self):
        with self.condition:
            self.identity_revision += 1
            self.verified_at = 0.0
            self.condition.notify_all()

    def publish(self, event):
        cursor = int(event["cursor"])
        fits = len(compact_json(event).encode("utf-8")) <= MAX_INLINE_NOTIFICATION_BYTES
        with self.condition:
            if cursor <= self.watermark:
                return
            if event.get("event_type") == RUNTIME_SETTINGS_CHANGED:
                self.invalidate()
            if fits:
                self.events.append(event)
            self.watermark = cursor
            self.condition.notify_all()

    def batch(self, cursor, limit):
        with self.condition:
            watermark = max(self.watermark, self.durable_cursor)
            events = [e for e in self.events if e["cursor"] > cursor][:limit]
            if not events or any(e["cursor"] != i for i, e in enumerate(events, cursor + 1)):
                return None
        # Controls and isolated-input filtering belong to the requesting actor.
        return {"cursor": watermark, "events": copy.deepcopy(events)}

    def verified(self, watermark, revision):
        with self.condition:
            if self.identity_revision == revision:
                self.durable_cursor = max(self.durable_cursor, watermark)
                self.verified_at = time.monotonic()

    def quiet(self, cursor, revision):
        # An active relay owns normal wakeups. A durable read also recovers
        # missed/late notifications, shared among all readers of this tail.
        now = time.monotonic()
        with self.condition:
            return (now - _relay_scan < 65 and now - self.verified_at < 120
                    and self.identity_revision == revision
                    and cursor == max(self.durable_cursor, self.watermark))

    def wait(self, cursor, revision, timeout, *, state=None):
        deadline = time.monotonic() + timeout
        with self.condition:
            while self.watermark <= cursor and self.identity_revision == revision:
                remaining = deadline - time.monotonic()
                if state is not None and state[1] is not None and not state[0].current(state[1]):
                    break
                if remaining <= 0 or shutdown_requested():
                    break
                # A draining socket owner has a separate shutdown event.
                self.condition.wait(min(0.25, remaining))


_relay_scan = float("-inf")


def relay_scanned():
    global _relay_scan
    _relay_scan = time.monotonic()


_lock = threading.Lock()
_tails = weakref.WeakValueDictionary()


def subscribe(resident_id):
    with _lock:
        tail = _tails.get(resident_id)
        if tail is None:
            tail = ConversationTail()
            _tails[resident_id] = tail
        return tail


def publish(event):
    with _lock:
        tail = _tails.get(event["resident_id"])
    if tail is not None:
        tail.publish(event)


def invalidate(resident_id=None):
    with _lock:
        tails = list(_tails.values()) if resident_id is None else [_tails.get(resident_id)]
    for tail in tails:
        if tail is not None:
            tail.invalidate()
