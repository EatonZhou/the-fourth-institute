from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol



class ResidentTerminalPort(Protocol):
    def consume_terminal(self, task_id: str) -> int | None: ...


class SystemEventPort(Protocol):
    def poll_all(self) -> dict[str, Any]: ...


@dataclass(frozen=True)
class LineageRuntimePorts:
    resident_terminals: ResidentTerminalPort
    system_events: SystemEventPort
