"""Bounded Web projection snapshots and background refresh admission."""
import logging
from _thread import start_new_thread
import time
import weakref
from dataclasses import dataclass, field
from threading import Event
from typing import NamedTuple

from .http_errors import failure_frames

LOGGER = logging.getLogger(__name__)


_NO_COLD_READ_VALUE = object()


class _Snapshot(NamedTuple):
    fresh_until: float = 0.
    retain_until: float = 0.
    value: object = _NO_COLD_READ_VALUE


@dataclass
class _Slot:
    # Each builder writes only to the slot it captured. Invalidations detach it.
    snapshot: _Snapshot = _Snapshot()
    refresh_generation: int = 0
    last_access: float = 0.
    building: dict = field(default_factory=dict)


@dataclass
class _Entry:
    current: _Slot = field(default_factory=_Slot)


class ProjectionCache:
    """Per-viewer projections. Only background refreshes coalesce."""

    def __init__(self, ttl_seconds, *, max_entries=128, stale_retention_seconds=300.0, on_ready=None):
        self.ttl_seconds = max(0.0, ttl_seconds)
        self.max_entries = max(1, max_entries)
        self.stale_retention_seconds = max(0.0, stale_retention_seconds)
        self._on_ready = on_ready
        self._slots = {}
        self._timers = {}

    @staticmethod
    def _expire_idle(owner, token):
        cache = owner()
        if cache is None or cache._timers.get(0) is not token:
            return
        # Release admission before scanning so a concurrent publication can
        # schedule its own cleanup even if this callback sees no values.
        cache._timers.pop(0, None)
        now = time.monotonic()
        for key, entry in cache._slots.copy().items():
            slot = entry.current
            if not slot.building and cache._retain_until(slot) <= now and cache._slots.get(key) is entry:
                cache._slots.pop(key, None)
        cache._schedule()

    def _retain_until(self, slot):
        return max(slot.snapshot.retain_until, slot.last_access + self.stale_retention_seconds)

    def _schedule(self):
        if self._timers:
            return
        deadlines = [self._retain_until(entry.current) for entry in self._slots.copy().values()
                     if entry.current.snapshot.retain_until and not entry.current.building]
        if not deadlines:
            return
        token = object()
        if self._timers.setdefault(0, token) is not token:
            return
        def expire_after(delay, owner):
            time.sleep(delay)
            ProjectionCache._expire_idle(owner, token)

        try:
            start_new_thread(expire_after, (max(.01, min(deadlines) - time.monotonic()), weakref.ref(self)))
        except RuntimeError:
            self._timers.pop(0, None)
            self._slots.clear()
            LOGGER.warning('Portal read cache expiry thread unavailable')

    def diagnostics(self):
        from management_common.memory_observation import json_footprint
        now = time.monotonic()
        slots = [entry.current for entry in self._slots.copy().values()]
        entries = [slot for slot in slots if slot.snapshot.value is not _NO_COLD_READ_VALUE]
        return {'entries': len(entries), 'inflight': sum(bool(s.building) for s in slots),
                'max_entries': self.max_entries, 'fresh_ttl_seconds': self.ttl_seconds,
                'stale_idle_seconds': self.stale_retention_seconds,
                'stale': sum(s.snapshot.fresh_until <= now for s in entries),
                'retention_overdue': sum(self._retain_until(s) <= now for s in entries),
                'expiry_timer': bool(self._timers), **json_footprint([s.snapshot.value for s in entries])}

    def get(self, key, builder, *, cold_value=_NO_COLD_READ_VALUE, cold_wait_seconds=0., stale_transform=None,
            allow_stale=True, stale_error_transform=None, fresh=False, refresh=False):
        slots = self._slots
        # Each key owns a replaceable slot, so a detached builder can finish
        # without publishing over a later read or an invalidation.
        entry = slots.setdefault(key, _Entry())
        slot = entry.current
        while len(slots) > self.max_entries:
            slots.pop(next(iter(slots.copy()), None), None)
        now = time.monotonic()
        snapshot = slot.snapshot
        value = snapshot.value
        retained = now < self._retain_until(slot)
        if retained and self.stale_retention_seconds:
            slot.last_access = now
        if not (fresh or refresh) and now < snapshot.fresh_until:
            return value
        has_stale = not fresh and allow_stale and value is not _NO_COLD_READ_VALUE and retained
        previous = value if has_stale else cold_value

        generation = slot.refresh_generation

        def publish(result):
            now = time.monotonic()
            slot.snapshot = _Snapshot(now + self.ttl_seconds if generation == slot.refresh_generation else 0., now + max(self.ttl_seconds, self.stale_retention_seconds), result)

        if previous is _NO_COLD_READ_VALUE:
            slot = entry.current = _Slot()
            generation = slot.refresh_generation
            slot.building[0] = True
            try:
                result = builder()
                publish(result)
                return result
            finally:
                slot.building.clear()
                self._schedule()

        # A reader without a snapshot can briefly join this build. Readers
        # with stale data always return immediately, even during a rebuild.
        wait_for_build = not has_stale and cold_wait_seconds > 0
        token = Event() if wait_for_build else object()

        def finish():
            slot.building.clear()
            if isinstance(token, Event):
                token.set()
            self._schedule()

        def rebuild():
            try:
                result = builder()
            except Exception as exc:
                if stale_error_transform:
                    publish(stale_error_transform(previous, exc))
                    if self._on_ready and self._slots.get(key) is entry and entry.current is slot:
                        self._on_ready(key)
                LOGGER.warning("Portal read cache rebuild failed: %s; frames=%s",
                               type(exc).__name__, failure_frames(exc))
            else:
                publish(result)
                if self._on_ready and self._slots.get(key) is entry and entry.current is slot:
                    self._on_ready(key)
            finally:
                finish()

        pending = slot.building.setdefault(0, token)
        if pending is token:
            try:
                start_new_thread(rebuild, ())
            except RuntimeError:
                finish()
                LOGGER.warning("Portal read cache refresh thread unavailable")
        if wait_for_build and isinstance(pending, Event) and pending.wait(cold_wait_seconds):
            # A permission or identity change may have detached this builder.
            current = slot.snapshot
            if (self._slots.get(key) is entry and entry.current is slot
                    and current is not snapshot and current.value is not _NO_COLD_READ_VALUE
                    and current.retain_until > now):
                if current.fresh_until <= time.monotonic() and stale_transform:
                    return stale_transform(current.value)
                return current.value
        return stale_transform(value) if has_stale and stale_transform else previous

    def mark_all_changed(self):
        """Expire values without detaching builders during a burst of changes."""
        for key in self._slots.copy():
            self.mark_changed(key)

    def mark_changed(self, key):
        entry = self._slots.get(key)
        if entry is not None:
            slot = entry.current
            slot.refresh_generation += 1
            _, until, value = slot.snapshot
            slot.snapshot = _Snapshot(0., until, value)

    def expire(self, key):
        entry = self._slots.get(key)
        if entry:
            _, retain_until, value = entry.current.snapshot
            if value is not _NO_COLD_READ_VALUE:
                entry.current = _Slot(_Snapshot(0., retain_until, value), last_access=entry.current.last_access)

    def invalidate(self, *, preserve_stale=False):
        if preserve_stale and self.stale_retention_seconds:
            for key in self._slots.copy():
                entry = self._slots.get(key)
                if entry and entry.current.snapshot.value is _NO_COLD_READ_VALUE:
                    self._slots.pop(key, None)
                else:
                    self.expire(key)
        else:
            self._slots = {}

    def discard(self, matches):
        for key in self._slots.copy():
            if matches(key):
                self._slots.pop(key, None)
