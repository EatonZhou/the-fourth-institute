"""Shared test fixtures for permission management."""

from management_portal import permission_system
from management_portal.hatg.catalog import instruction_catalog
from management_portal.hatg.contracts import InstructionContext


def attempt(name, actor, arguments):
    """A call as it arrives: the entry check on the arguments, then the handler."""
    permission_system.authorize_instruction(instruction_catalog()[name], arguments, InstructionContext(caller=actor, entry="web"))
    return permission_system.manage(name, arguments, actor=actor)
