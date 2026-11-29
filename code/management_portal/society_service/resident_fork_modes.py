"""Canonical Fork selection, shared by registration, templates and records."""
from __future__ import annotations

MODES = frozenset({"full", "compacted", "recent", "message"})


def selection(mode: str, recent_rounds=None) -> tuple[str, int | None]:
    if not isinstance(mode, str) or mode not in MODES:
        raise ValueError("fork_mode 必须是 full、compacted、recent 或 message")
    if mode == "recent":
        if type(recent_rounds) is not int or recent_rounds < 1:
            raise ValueError("fork_mode=recent 需要正整数 recent_rounds")
    elif recent_rounds is not None:
        raise ValueError("recent_rounds 只用于 fork_mode=recent")
    return mode, recent_rounds
