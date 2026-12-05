"""Authorized conversation tails shared among chats of the same actor and channel."""
from collections import deque
from threading import Event, Lock, Thread
import logging
import time


class Tail:
    def __init__(self, start):
        self.floor = start
        self.cursor = start
        self.items = deque()
        self.used = time.monotonic()
        self.ready = Event()


class Watches:
    def __init__(self, wake):
        self.wake = wake
        self.lock = Lock()
        self.tails = {}
        self.closed = Event()

    def events(self, client, actor, resident, cursor):
        key = (client.channel, actor, resident)
        with self.lock:
            tail = self.tails.get(key)
            if tail is None:
                tail = self.tails[key] = Tail(cursor)
                Thread(target=self._follow, args=(key, client, tail), daemon=True,
                       name="telepus-conversation-watch").start()
            tail.used = time.monotonic()
        if tail.ready.wait(1):
            with self.lock:
                if tail.floor <= cursor <= tail.cursor:
                    return [i for i in tail.items if i['cursor'] > cursor], tail.cursor
        # Overflow, a slow first subscription, or a reconnect. Use the authorized
        # read path and keep the chat's durable cursor until acceptance commits.
        return client.events(actor, resident, cursor)

    def _follow(self, key, client, tail):
        _, actor, resident = key
        try:
            while not self.closed.is_set():
                try:
                    source = client.subscribe(actor, 'WatchConversationEvents',
                                              {'resident_id': resident, 'after_cursor': tail.cursor})
                    try:
                        for batch in source:
                            with self.lock:
                                if self.closed.is_set() or time.monotonic()-tail.used > 125:
                                    return
                                previous = tail.cursor
                                for item in batch:
                                    if item.get('snapshot_required'):
                                        tail.floor = int(item['cursor'])
                                        tail.items.clear()
                                    if isinstance(item.get('event'),dict):
                                        tail.items.append(item)
                                        if len(tail.items) > 1024:
                                            tail.floor = tail.items.popleft()['cursor']
                                    tail.cursor = int(item['cursor'])
                                tail.ready.set()
                            if tail.cursor != previous:
                                self.wake.set()
                    finally:
                        source.close()
                except Exception as exc:
                    logging.getLogger(__name__).warning("Conversation subscription interrupted (%s)", type(exc).__name__)
                tail.ready.clear()
                if time.monotonic()-tail.used > 125 or self.closed.wait(2):
                    return
        finally:
            with self.lock:
                self.tails.pop(key, None)
