"""Shared test fixtures for hatg isa kernel."""

from __future__ import annotations

from tests.support.isa_test_support import installed_instruction_store
import uuid
from typing import Any
import pytest
from management_common.portal.database import portal_database
from management_portal.hatg.catalog import instruction_catalog
from management_portal.hatg.contracts import InstructionCall, InstructionContext
from management_portal.hatg.kernel import InstructionKernel, OwnerBinding


OWNER = "execution"


CONTEXT = InstructionContext(caller="alice", entry="web")


class FakeExecution:
    """Handlers for every instruction ExecutionService owns; each call is counted."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.versions: dict[str, Any] = {}
        self.failures: list[Exception] = []  # raised by the next calls, in order

    def handler(self, name: str):
        def run(invocation) -> dict[str, Any]:
            self.calls.append((name, dict(invocation.arguments)))
            if self.failures:
                raise self.failures.pop(0)
            return {"call": len(self.calls), "account_id": invocation.arguments.get("account_id", "")}

        return run

    def binding(self) -> OwnerBinding:
        names = [name for name, item in instruction_catalog().items() if item.owner == OWNER]
        return OwnerBinding(
            owner=OWNER,
            handlers={name: self.handler(name) for name in names},
            version_of=lambda invocation, object_id: self.versions.get(object_id),
        )


@pytest.fixture
def fake():
    return FakeExecution()


@pytest.fixture
def kernel(fake):
    store = installed_instruction_store(portal_database(schema=f"isa_kernel_{uuid.uuid4().hex[:8]}"))
    return InstructionKernel(fake.binding(), store=store, authorize=lambda *args: None)


def scheduler_call(**controls: Any) -> InstructionCall:
    return InstructionCall.from_payload({
        "instruction": "UpdateProviderAccount",
        "arguments": {
            "account_id": "acct_one", "max_concurrency": 2,
            "dispatch_interval_min_seconds": 1, "dispatch_interval_max_seconds": 5,
        },
        **controls,
    })
