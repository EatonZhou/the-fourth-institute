"""Dependencies of entry routing and committed projection recovery."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .kernel import Authorizer, InstructionKernel


@dataclass(frozen=True)
class EntryPorts:
    """Portal binds these dependencies before presenting the ISA to callers."""

    authorize_page_principal: Callable[[Mapping[str, Any]], str]
    authorize_instruction: Authorizer
    instruction_requirement: Callable[[str], dict[str, Any]]
    retry_projections: Callable[[list[dict[str, Any]], str], None]
    native_providers: Callable[[], tuple[str, ...]]
    kernel_builders: Mapping[str, Callable[[], InstructionKernel]]


_installed: EntryPorts | None = None


def install_entry_ports(ports: EntryPorts) -> None:
    global _installed
    if _installed is not None and _installed != ports:
        raise RuntimeError("HATG entry ports are already assembled")
    _installed = ports


def entry_ports() -> EntryPorts:
    if _installed is None:
        raise RuntimeError("HATG entry ports have not been assembled")
    return _installed
