"""Job execution callbacks supplied by the Society search workflow."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


CONTRACT = "system_surface_search.v1"


@dataclass(frozen=True)
class SearchRuntime:
    cancel_run: Callable[..., dict | None]


_runtime: SearchRuntime | None = None


def install(runtime: SearchRuntime) -> None:
    global _runtime
    if _runtime is not None and _runtime != runtime:
        raise RuntimeError("Semantic search runtime already assembled")
    _runtime = runtime


def runtime() -> SearchRuntime:
    if _runtime is None:
        raise RuntimeError("Semantic search runtime has not been assembled")
    return _runtime
