"""Shared test fixtures for instruction execution lookup."""

from management_portal.hatg import routing
from management_portal.hatg.contracts import InstructionCall, InstructionContext


def lookup(arguments, actor="alice"):
    return routing.execute(InstructionCall("GetInstructionExecution", arguments), InstructionContext(actor, "web"))
