from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol



class SystemEventPort(Protocol):
    def poll_all(self) -> dict[str, Any]: ...


@dataclass(frozen=True)
class LineageRuntimePorts:
    system_events: SystemEventPort
