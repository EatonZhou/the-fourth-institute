"""Core API for contributions assembled by the Portal package."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class FeatureContributions:
    read: Callable[[str], tuple[tuple[str, Any], ...]]
    related_types: Callable[[], frozenset[str]]
    resident_input_variants: Callable[[dict, str], dict | None]


_installed: FeatureContributions | None = None


def install(provider: FeatureContributions) -> None:
    """Bind the implementation once per process, before executing owners."""
    global _installed
    if _installed is not None and _installed != provider:
        raise RuntimeError("Portal feature contributions already installed")
    _installed = provider


def _provider() -> FeatureContributions:
    if _installed is None:
        raise RuntimeError("Portal feature contributions have not been assembled")
    return _installed


def contributions(hook: str) -> tuple[tuple[str, Any], ...]:
    return _provider().read(hook)


def contribution(hook: str) -> Any | None:
    ordered = contributions(hook)
    return ordered[0][1] if ordered else None


def related_types() -> frozenset[str]:
    return _provider().related_types()


def resident_input_variants(snapshot: dict, prompt: str) -> dict | None:
    return _provider().resident_input_variants(snapshot, prompt)


def state_declarations():
    """StateDeclaration instances contributed by installed feature packages."""
    return tuple(part for _, part in contributions("state.declarations"))
