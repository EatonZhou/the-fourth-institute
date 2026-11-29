"""Delay calculations for operations that retry after a failure."""

from __future__ import annotations


def next_delay(current: float, maximum: float, *, multiplier: float = 2) -> float:
    """Advance a retry interval by one step, stopping at its ceiling."""
    return min(maximum, current * multiplier)


def delay_at(initial: float, maximum: float, step: int) -> float:
    """Return the doubling interval at zero-based step, including persisted counts."""
    delay = initial
    for _ in range(max(0, step)):
        if delay >= maximum:
            return maximum
        delay = next_delay(delay, maximum)
    return min(delay, maximum)


def linear_delay(interval: float, step: int, *, maximum: float | None = None) -> float:
    """Wait one interval after the first failed attempt, two after the second."""
    delay = interval * (step + 1)
    return delay if maximum is None else min(maximum, delay)
