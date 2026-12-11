"""Publish complete provider generations, including the types their loaders covered."""
from contextlib import contextmanager
from threading import local
from types import MappingProxyType


class _Generation:
    def __init__(self, entries, loaded):
        self.entries = MappingProxyType(entries.copy())
        self.loaded = loaded
        self.successor = {}


class _Stage:
    def __init__(self, entries, loaded):
        self.entries = entries.copy()
        self.loaded = set(loaded)
        self.writes = []

    def register(self, kinds, provider, replace, label):
        conflicts = [kind for kind in kinds if kind in self.entries]
        if conflicts and not replace:
            raise ValueError(f"{label} already registered: {', '.join(conflicts)}")
        self.entries.update(dict.fromkeys(kinds, provider))
        self.writes.append((kinds, provider, replace, label))


_MANUAL = object()


class ProviderRegistry:
    def __init__(self):
        self._published = _Generation({}, frozenset())
        self._local = local()

    def _current(self):
        # The pointer is a hint. A publisher can pause after linking its
        # generation, so follow published successors to the current snapshot.
        current = self._published
        while (successor := current.successor.get("next")) is not None:
            current = successor
        return current

    def _view(self):
        staged = getattr(self._local, "stage", None)
        return staged if staged is not None else self._current()

    def _entries(self):
        return self._view().entries

    def registered_types(self):
        return frozenset(self._entries())

    def loaded(self, kind):
        covered = self._view().loaded
        return None in covered or kind in covered

    def _register(self, kinds, provider, replace, label):
        stage = getattr(self._local, "stage", None)
        if stage is None:
            with self.transaction() as stage:
                stage.register(kinds, provider, replace, label)
        else:
            stage.register(kinds, provider, replace, label)

    @contextmanager
    def transaction(self, *, requested=_MANUAL):
        parent = getattr(self._local, "stage", None)
        base = parent if parent is not None else self._current()
        stage = _Stage(base.entries, base.loaded)
        self._local.stage = stage
        try:
            yield stage
        finally:
            self._local.stage = parent
        if not stage.writes and stage.loaded == base.loaded:
            return
        if parent is not None:
            parent.entries = stage.entries
            parent.writes.extend(stage.writes)
            parent.loaded.update(stage.loaded)
        else:
            self._publish(base, stage, requested)

    def _publish(self, base, stage, requested):
        entries = stage.entries
        while True:
            candidate = _Generation(entries, base.loaded.union(stage.loaded))
            # dict.setdefault atomically installs one fully built successor. A
            # paused publisher owns no slot. Only completed publications race.
            winner = base.successor.setdefault("next", candidate)
            if winner is candidate:
                self._published = candidate
                return
            base = self._current()
            if requested is not _MANUAL and (requested in base.loaded or None in base.loaded):
                return
            # Preserve unrelated publications and recheck registration conflicts
            # without re-running provider installers or any of their callbacks.
            merged = _Stage(base.entries, base.loaded)
            for write in stage.writes:
                merged.register(*write)
            entries = merged.entries
