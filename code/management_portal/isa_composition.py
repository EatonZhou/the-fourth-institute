"""Wire the HATG entry to the Portal owners in this process."""
from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from .hatg.entry_ports import EntryPorts, install_entry_ports

if TYPE_CHECKING:
    from .hatg.contracts import InstructionContext
    from .hatg.declarations import InstructionDeclaration
    from .hatg.kernel import InstructionKernel


def _authorize_page_principal(identity: Mapping[str, Any]) -> str:
    from .web.page_api_auth import authorize

    return authorize(identity)


def _authorize_instruction(
    declaration: InstructionDeclaration, arguments: Mapping[str, Any],
    context: InstructionContext, *, instruction_id: str = "",
) -> None:
    from .permission_system import authorize_instruction

    authorize_instruction(declaration, arguments, context, instruction_id=instruction_id)

def _instruction_requirement(name: str) -> dict[str, Any]:
    from .permission_system import instruction_requirement

    return instruction_requirement(name)


def _retry_projections(failures: list[dict[str, Any]], caller: str) -> None:
    from .society_service import get_society_service

    get_society_service().lineage.retry_lineage_projections(failures, caller)


# The owner constructors are intentionally lazy. A catalog-only entry has no
# reason to import every owner's handlers or initialize an execution store.
def _resource_kernel() -> InstructionKernel:
    from .resources.isa import build_kernel

    return build_kernel()


def _execution_kernel() -> InstructionKernel:
    from .execution.isa import build_kernel

    return build_kernel()


def _society_kernel() -> InstructionKernel:
    from .society_service.isa import build_kernel

    return build_kernel()


def _web_kernel() -> InstructionKernel:
    from .web.web_isa import build_kernel

    return build_kernel()


def _native_providers() -> tuple[str, ...]:
    from .execution.providers.catalog import AGENT_PROVIDERS

    return tuple(AGENT_PROVIDERS)


def install() -> None:
    install_entry_ports(EntryPorts(
        authorize_page_principal=_authorize_page_principal,
        authorize_instruction=_authorize_instruction,
        instruction_requirement=_instruction_requirement,
        retry_projections=_retry_projections,
        native_providers=_native_providers,
        kernel_builders={
            "resource": _resource_kernel,
            "execution": _execution_kernel,
            "lineage": _society_kernel,
            "web": _web_kernel,
        },
    ))
