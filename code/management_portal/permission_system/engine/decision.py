"""Decisions for one principal using the current action and resource paths.

Index each enabled row once. A matching permit and any matching denial
necessarily share both paths at decision time. No permit/denial cross
product or cached resource ancestry is needed.
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence

from .model import DENY, Coverage, Decision, Entry


class Grants:
    """Enabled entries on the principal's path, in store order."""

    def __init__(self, entries: Iterable[Entry], *, managed_root: str = "") -> None:
        self.managed_root = managed_root
        self.entries = tuple(entry for entry in entries if not entry.disabled)
        self._permits: dict[str, dict[str, list[tuple[int, Entry]]]] = {}
        self._denies: dict[str, dict[str, list[tuple[int, Entry]]]] = {}
        for position, entry in enumerate(self.entries):
            index = self._denies if entry.effect == DENY else self._permits
            index.setdefault(entry.a, {}).setdefault(entry.r, []).append((position, entry))

    @staticmethod
    def _match(by_resource, r_path, now, best=None):
        # Keep the first live row in store order, even when multiple ancestors
        # match or a temporary entry at the same position has expired.
        for resource in r_path:
            for candidate in by_resource.get(resource, ()):
                if best is not None and candidate[0] >= best[0]:
                    break
                if candidate[1].live(now):
                    best = candidate
                    break
        return best

    def denial(self, a_path: Sequence[str], r_path: Sequence[str], now: float) -> Entry | None:
        """First live explicit denial, including when a domain supplies its own permit."""
        if self._manages(a_path, r_path):
            return None
        best = None
        for action in a_path:
            rows = self._denies.get(action)
            if rows:
                best = self._match(rows, r_path, now, best)
        return best[1] if best else None

    def _manages(self, a_path, r_path):
        return self.managed_root and "@admin" in a_path and self.managed_root in r_path

    def decide(self, a_path: Sequence[str], r_path: Sequence[str], now: float, *, deny_only=False) -> Decision:
        if self._manages(a_path, r_path):
            return Decision(True, managed_root=self.managed_root)
        if deny_only:
            denial = self.denial(a_path, r_path, now)
            return Decision(denial is None, deny=denial)
        for action in a_path:
            rows = self._permits.get(action)
            if rows:
                permit = self._match(rows, r_path, now)
                if permit:
                    denial = self.denial(a_path, r_path, now)
                    return Decision(False, deny=denial) if denial else Decision(True, permit=permit[1])
        return Decision(False)

    def coverage(self, a_path: Sequence[str], now: float) -> Coverage:
        """R nodes reached by live permits and denials for this action."""
        def covered(index):
            return frozenset(resource for action in a_path
                             for resource, rows in index.get(action, {}).items()
                             if any(entry.live(now) for _, entry in rows))
        managed = frozenset([self.managed_root]) if self.managed_root and "@admin" in a_path else frozenset()
        return Coverage(covered(self._permits), covered(self._denies), managed)
