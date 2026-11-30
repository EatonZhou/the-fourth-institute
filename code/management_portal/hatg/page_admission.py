"""Request-local admission to native page instructions, before authorization or replay."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from .contracts import InstructionCall, InstructionContext, InstructionError


@dataclass(frozen=True)
class PageAdmission:
    call: InstructionCall
    caller: str
    entry: str
    level: str
    lineage_id: str = ""


_active: ContextVar[PageAdmission | None] = ContextVar("page_admission", default=None)


@contextmanager
def bind(admission):
    token = _active.set(admission)
    try:
        yield
    finally:
        _active.reset(token)


def current(call: InstructionCall, context: InstructionContext):
    value = _active.get()
    if value and value.call is call and (value.caller, value.entry) == (context.caller, context.entry):
        return value
    return None


def require(declaration, call, context):
    if declaration.page_access:
        value = current(call, context)
        if value is None or value.level not in {"session", declaration.page_access}:
            raise InstructionError("instruction.forbidden", "需要经过验证的页面身份")


def resource_principal(verified_caller, lineage_id, call, context):
    # Service RPC authenticates the actor. Recheck the weaker principal route
    # at this owner; neither a signed actor nor a lineage ID proves a login.
    from management_common.principal.principal_core import actor_principal
    from .entry_ports import entry_ports

    kind = actor_principal(verified_caller).kind
    actor = entry_ports().authorize_page_principal({"id": verified_caller, "type": {"user": "user", "resident": "agent"}.get(kind),
                       "lineage_id": lineage_id})
    return PageAdmission(call, actor, context.entry, "principal")
