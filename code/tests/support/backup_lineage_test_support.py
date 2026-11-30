"""Shared test fixtures for backup lineage."""

from management_portal.hatg.contracts import InstructionCall, InstructionContext
from management_portal.society_service.isa import build_kernel
from tests.support.lineage_primitives_test_support import ACTOR


def call(name, arguments):
    result = build_kernel().execute(InstructionCall.from_payload({
        "instruction": name, "arguments": arguments,
    }), InstructionContext(caller=ACTOR, entry="web"))
    return result.raise_for_error()
