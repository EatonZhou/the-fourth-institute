"""Shared test fixtures for prompt injection."""

from __future__ import annotations


def _invocation(name, **arguments):
    from management_portal.hatg import catalog
    from management_portal.hatg.contracts import InstructionCall, InstructionContext
    from management_portal.hatg.kernel import Invocation

    return Invocation(
        declaration=catalog.instruction_catalog()[name],
        call=InstructionCall.from_payload({"instruction": name, "arguments": arguments}),
        context=InstructionContext(caller="CASE-A", entry="web"),
        instruction_id="inst_lin_promptinj",
    )
