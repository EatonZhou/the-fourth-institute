"""The general PAR engine: runs the instance of any permission scheme.

It knows trees, entries and stored element positions, nothing about the
Portal.  A decision costs one database statement — the instance version
number, the principal's position and the requested resources' paths — and
then hash lookups in the principal's cached ``Grants``.  The cache holds the
rows that apply to each principal; each hit must match the version, principal and path observed by the reader.  Resource paths are never cached, so a resource that moves needs no
new version.  Every entry is a stored row, the rows the rules generated and
the rows added by hand alike.
"""
from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping, Sequence

from .decision import Grants
from .model import DENY, PERMIT, Coverage, Decision, Entry, Node, Tree
from .store import Snapshot, Store

__all__ = ["Coverage", "DENY", "Decision", "Engine", "Entry", "Grants", "Node", "PERMIT", "Snapshot", "Store", "Tree"]


class Engine:
    """``represents`` names the principal another one stands for ("" for none): only the represented path supplies policy."""

    def __init__(self, trees: Mapping[str, Tree], store: Store, *,
                 clock: Callable[[], float] = time.time, cache_size: int = 4096,
                 represents: Callable[[str], str] | None = None) -> None:
        self.trees = dict(trees)
        self.store = store
        self.clock = clock
        self.represents = represents
        self._cache_size = max(0, cache_size)
        self._cache = {}

    # -- positions -------------------------------------------------------------------

    def a_path(self, action: str) -> tuple[str, ...]:
        return self.trees["A"].element_path(action)

    def path(self, tree: str, element: str, stored: Sequence[str] | None = None) -> tuple[str, ...]:
        """An element's root-to-element path: its stored path, else its declared or default place."""
        if stored:
            return tuple(stored)
        return self.trees[tree].element_path(element)

    # -- grants ----------------------------------------------------------------------

    def _grants(self, principal: str, path: tuple[str, ...], version: int) -> Grants:
        # A rolled-back revision can later be committed with different entries.
        # The transaction reads its own grants without publishing them to readers.
        if self.store.database._current_connection() is not None:
            return Grants(self.store.entries_for(path, recipient=principal))
        cache = self._cache
        slot = hash(principal) % max(1, self._cache_size)
        key = (version, principal, path)
        cached = cache.get(slot)
        if cached is not None and cached[0] == key:
            return cached[1]
        grants = Grants(self.store.entries_for(path, recipient=principal))
        if self._cache_size:
            cache[slot] = (key, grants)
        return grants

    def snapshot(self, principal: str, resources: Iterable[str] = ()) -> Snapshot:
        """What a decision reads, from this engine's scheme."""
        declared = self.trees["R"].nodes
        return self.store.snapshot(principal, [item for item in dict.fromkeys(resources) if item not in declared])

    def grants(self, principal: str, resources: Iterable[str] = (), *,
               snapshot: Snapshot | None = None) -> tuple[tuple[str, ...], Grants, dict[str, tuple[str, ...]]]:
        """The principal's path and Grants, plus the current paths of ``resources``, from one read.

        A representative uses the represented principal's policy path exclusively.
        The original caller remains the recipient of its own temporary credentials.
        """
        resources = list(dict.fromkeys(resources))
        owner = self.represents(principal) if self.represents else ""
        subject = owner or principal
        if snapshot is None:
            snapshot = self.snapshot(subject, resources)
            stored = snapshot.principal
        elif subject != principal:
            stored = self.store.paths("P", [subject]).get(subject)
        else:
            stored = snapshot.principal
        path = self.path("P", subject, stored)
        grants = self._grants(principal, path, snapshot.version)
        return path, grants, {item: self.path("R", item, snapshot.resources.get(item)) for item in resources}

    def forget(self) -> None:
        self._cache = {}

    # -- questions -------------------------------------------------------------------

    def decide(self, principal: str, requests: Sequence[tuple[str, str]], *,
               snapshot: Snapshot | None = None, deny_only: frozenset[int] = frozenset(), trace=None) -> list[Decision]:
        """One decision per ``(action, resource)`` for the principal."""
        if not requests:
            return []
        _path, grants, paths = self.grants(principal, [resource for _action, resource in requests], snapshot=snapshot)
        if trace is not None:
            trace.extend({"p_path": list(_path), "a_path": list(self.a_path(action)),
                          "r_path": list(paths[resource]), "deny_only": index in deny_only}
                         for index, (action, resource) in enumerate(requests))
        now = self.clock()
        return [grants.decide(self.a_path(action), paths[resource], now, deny_only=index in deny_only)
                for index, (action, resource) in enumerate(requests)]

    def coverage(self, principal: str, action: str) -> Coverage:
        _path, grants, _paths = self.grants(principal)
        return grants.coverage(self.a_path(action), self.clock())

    def covered(self, principal: str, action: str, *, kind: str = "", ids: Sequence[str] | None = None) -> list[str]:
        """Reverse query: the stored resources the principal may do ``action`` on, filtered in the database."""
        coverage = self.coverage(principal, action)
        return self.store.covered(coverage.permit, coverage.deny, kind=kind, ids=ids)
